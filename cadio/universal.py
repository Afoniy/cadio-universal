from __future__ import annotations

"""Constrained affine optimizer for sketch-derived CadQuery cut features.

The engine edits only explicitly recognized sketch/profile calls belonging to
cut(), cutBlind() or cutThruAll() operations. It preserves the source's other
CAD operations, and accepts a candidate only after rebuilding and checking the
real OpenCascade B-Rep, volume, bounds, solid count and sampled wall clearances.
It is intentionally not a general Python sandbox or a load-specific FEA solver.
"""

import ast
import csv
import json
import math
import statistics
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
from scipy.optimize import minimize

from cadio.validation.legacy_integration import (
    CandidateValidationError, SectionMeasurement, append_thickness_diagnostic,
    append_validation_check, brep_only_validation_report, build_brep_integrity_result,
    build_candidate_validation_report, inconclusive_candidate_report,
    measure_sections_detailed, saved_best_rebuild_check,
)


PROFILE_METHODS = {
    "circle", "rect", "slot2D", "ellipse", "polygon", "polyline", "spline",
    "moveTo", "lineTo", "threePointArc", "radiusArc", "tangentArcPoint",
    "hLine", "vLine", "polarLine", "sagittaArc", "ellipseArc", "bezier",
    "splineApprox", "parametricCurve", "line", "hLineTo", "vLineTo", "polarLineTo",
    "hole", "cboreHole", "cskHole",
}
CUT_PROFILE_CALLS = {
    "circle", "rect", "slot2D", "ellipse", "polygon", "polyline", "spline",
    "moveTo", "lineTo", "threePointArc", "radiusArc", "tangentArcPoint",
    "hLine", "vLine", "polarLine", "sagittaArc", "ellipseArc", "bezier",
    "splineApprox", "parametricCurve", "line", "hLineTo", "vLineTo", "polarLineTo",
    "hole", "cboreHole", "cskHole",
}
CUT_METHODS = {"cut", "cutBlind", "cutThruAll"}
COMPOSITE_TOOL_METHODS = {
    "union", "intersect", "fuse", "cut", "cutBlind", "cutThruAll", "combine",
}
DIRECT_HOLE_METHODS = {"hole", "cboreHole", "cskHole"}
# These sketch operators create genuine curves but cannot be rewritten by
# editing only their endpoint literals. For cut(tool), transform the complete
# generated cutter with an OpenCascade affine transform instead.
GENERIC_AFFINE_METHODS = {
    "threePointArc", "radiusArc", "tangentArcPoint", "sagittaArc", "polarLine",
    "ellipseArc", "bezier", "spline", "splineApprox", "parametricCurve", "line",
    "hLineTo", "vLineTo", "polarLineTo",
}
PLANE_NORMAL_AXIS = {"XY": "Z", "XZ": "Y", "YZ": "X"}
AXIS_VECTOR = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}
AXIS_INDEX = {"X": 1, "Y": 2, "Z": 3}


@dataclass
class CutFeature:
    index: int
    operation: str
    plane: str
    section_axis: str
    profile_types: list[str]
    expression_span: tuple[int, int]
    line: int
    column: int
    variable_chain: list[str]
    parameter_kind: str
    profile_calls: list[ast.Call] = field(default_factory=list, repr=False, compare=False)
    profile_ids: dict[int, int] = field(default_factory=dict, repr=False, compare=False)
    helper_call: ast.Call | None = field(default=None, repr=False, compare=False)
    boolean_tool: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "operation": self.operation,
            "plane": self.plane,
            "section_axis": self.section_axis,
            "profile_types": list(self.profile_types),
            "line": self.line,
            "column": self.column,
            "variable_chain": list(self.variable_chain),
            "parameter_kind": self.parameter_kind,
            "boolean_composition": self.boolean_tool,
            "profiles": [
                {"profile_id": self.profile_ids.get(id(call)), "type": _method(call), "line": call.lineno, "column": call.col_offset}
                for call in self.profile_calls
            ],
        }


def _method(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _span(source: str, node: ast.AST) -> tuple[int, int]:
    lines = source.splitlines(keepends=True)

    def col(line_no: int, byte_col: int) -> int:
        line = lines[line_no - 1]
        return len(line.encode("utf-8")[:byte_col].decode("utf-8"))

    start = sum(map(len, lines[: node.lineno - 1])) + col(node.lineno, node.col_offset)
    end = sum(map(len, lines[: node.end_lineno - 1])) + col(node.end_lineno, node.end_col_offset)
    return start, end


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}


def _assignments(tree: ast.AST, *, before: ast.AST | None = None) -> dict[str, ast.AST]:
    """Resolve visible assignments without leaking sibling lexical scopes.

    Module assignments remain visible to functions; assignments inside the
    lexical function containing ``before`` override them. Sibling functions,
    nested classes and lambdas are never searched as if they shared locals.
    Control-flow blocks remain conservatively flattened (static AST only).
    """
    scope_types = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    path = set()
    cursor = before
    while cursor is not None:
        path.add(cursor)
        cursor = parents.get(cursor)

    scopes: list[ast.AST] = []
    if isinstance(tree, ast.Module):
        scopes.append(tree)
        if before is not None:
            chain = []
            cursor = before
            while cursor is not None and cursor is not tree:
                if isinstance(cursor, scope_types):
                    chain.append(cursor)
                cursor = parents.get(cursor)
            # Module globals first; the innermost lexical scope wins on name clashes.
            scopes.extend(reversed(chain))
    else:
        scopes.append(tree)

    found: dict[str, ast.AST] = {}
    before_position = (before.lineno, before.col_offset) if before is not None else None
    for scope in scopes:
        scoped_nodes: list[ast.AST] = []
        stack: list[ast.AST] = [scope]
        while stack:
            current = stack.pop()
            scoped_nodes.append(current)
            for child in ast.iter_child_nodes(current):
                if isinstance(child, scope_types):
                    continue
                stack.append(child)
        nodes = sorted(
            (n for n in scoped_nodes if isinstance(n, (ast.Assign, ast.AnnAssign))),
            key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)),
        )
        for node in nodes:
            if before_position is not None and scope is scopes[-1]:
                end_position = (
                    getattr(node, "end_lineno", node.lineno),
                    getattr(node, "end_col_offset", node.col_offset),
                )
                if end_position >= before_position:
                    continue
            value = node.value
            if value is None:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    found[target.id] = value
    return found

def _resolve_calls(
    expr: ast.AST,
    assignments: dict[str, ast.AST],
    *,
    seen=None,
    depth=0,
    functions=None,
    call_stack=None,
):
    """Resolve CadQuery calls through assignments and simple helper returns."""
    seen = set() if seen is None else seen
    functions = {} if functions is None else functions
    call_stack = set() if call_stack is None else call_stack

    calls: list[ast.Call] = []
    names: list[str] = []

    if depth > 100:
        return calls, names

    if isinstance(expr, ast.Name):
        if expr.id not in seen and expr.id in assignments:
            seen.add(expr.id)
            names.append(expr.id)
            c, n = _resolve_calls(
                assignments[expr.id], assignments,
                seen=seen, depth=depth + 1,
                functions=functions, call_stack=call_stack,
            )
            calls.extend(c)
            names.extend(n)
        return calls, names

    if isinstance(expr, ast.Call):
        calls.append(expr)

        if isinstance(expr.func, ast.Attribute):
            c, n = _resolve_calls(
                expr.func.value, assignments,
                seen=seen, depth=depth + 1,
                functions=functions, call_stack=call_stack,
            )
            calls.extend(c)
            names.extend(n)

        elif isinstance(expr.func, ast.Name):
            function_name = expr.func.id
            function = functions.get(function_name)

            if (
                function is not None
                and function_name not in call_stack
                and function.lineno < expr.lineno
                and not isinstance(function, ast.AsyncFunctionDef)
            ):
                # Deliberately support only straight-line helpers with one
                # direct return. Branches, loops and variadic arguments need
                # separate control-flow analysis.
                direct_returns = [
                    statement for statement in function.body
                    if isinstance(statement, ast.Return)
                ]
                allowed_statements = (
                    ast.Assign, ast.AnnAssign, ast.Expr, ast.Return,
                    ast.Import, ast.ImportFrom, ast.Pass,
                )
                straight_line = all(
                    isinstance(statement, allowed_statements)
                    for statement in function.body
                )

                positional = list(function.args.posonlyargs) + list(function.args.args)
                keyword_only = list(function.args.kwonlyargs)
                has_variadic = (
                    function.args.vararg is not None
                    or function.args.kwarg is not None
                )
                supplied = {}
                valid_call = (
                    straight_line
                    and len(direct_returns) == 1
                    and not has_variadic
                    and not any(isinstance(arg, ast.Starred) for arg in expr.args)
                    and not any(keyword.arg is None for keyword in expr.keywords)
                    and len(expr.args) <= len(positional)
                )

                if valid_call:
                    for parameter, argument in zip(positional, expr.args):
                        supplied[parameter.arg] = argument

                    keyword_values = {}
                    for keyword in expr.keywords:
                        if keyword.arg in keyword_values:
                            valid_call = False
                            break
                        keyword_values[keyword.arg] = keyword.value

                    positional_only_names = {
                        item.arg for item in function.args.posonlyargs
                    }

                    if valid_call:
                        default_start = len(positional) - len(function.args.defaults)
                        for index, parameter in enumerate(positional):
                            if parameter.arg in supplied:
                                if parameter.arg in keyword_values:
                                    valid_call = False
                                    break
                            elif (
                                parameter.arg in keyword_values
                                and parameter.arg not in positional_only_names
                            ):
                                supplied[parameter.arg] = keyword_values.pop(parameter.arg)
                            elif index >= default_start:
                                supplied[parameter.arg] = function.args.defaults[index - default_start]
                            else:
                                valid_call = False
                                break

                    if valid_call:
                        for parameter, default in zip(keyword_only, function.args.kw_defaults):
                            if parameter.arg in keyword_values:
                                supplied[parameter.arg] = keyword_values.pop(parameter.arg)
                            elif default is not None:
                                supplied[parameter.arg] = default
                            else:
                                valid_call = False
                                break

                    if keyword_values:
                        valid_call = False

                if valid_call:
                    return_node = direct_returns[0]
                    local_assignments = dict(supplied)
                    local_assignments.update(_assignments(function, before=return_node))

                    nested_stack = set(call_stack)
                    nested_stack.add(function_name)

                    c, n = _resolve_calls(
                        return_node.value,
                        local_assignments,
                        seen=set(),
                        depth=depth + 1,
                        functions=functions,
                        call_stack=nested_stack,
                    )
                    calls.extend(c)
                    names.append(function_name)
                    names.extend(n)

        for arg in expr.args:
            c, n = _resolve_calls(
                arg, assignments,
                seen=seen, depth=depth + 1,
                functions=functions, call_stack=call_stack,
            )
            calls.extend(c)
            names.extend(n)

        for keyword in expr.keywords:
            c, n = _resolve_calls(
                keyword.value, assignments,
                seen=seen, depth=depth + 1,
                functions=functions, call_stack=call_stack,
            )
            calls.extend(c)
            names.extend(n)

    elif isinstance(expr, ast.Attribute):
        c, n = _resolve_calls(
            expr.value, assignments,
            seen=seen, depth=depth + 1,
            functions=functions, call_stack=call_stack,
        )
        calls.extend(c)
        names.extend(n)

    return calls, names


def _explicit_plane(calls: list[ast.Call]) -> str | None:
    planes = []
    for call in calls:
        if _method(call) != "Workplane" or not call.args:
            continue
        value = call.args[0]
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            plane = value.value.upper()
            if plane in PLANE_NORMAL_AXIS:
                planes.append(plane)
    if not planes:
        return None
    unique = sorted(set(planes))
    if len(unique) != 1:
        raise ValueError(f"В одной операции обнаружены разные рабочие плоскости: {', '.join(unique)}.")
    return unique[0]


def _face_selector_axis(calls: list[ast.Call]) -> str | None:
    axes = set()
    for call in calls:
        if _method(call) != "faces" or not call.args:
            continue
        arg = call.args[0]
        if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
            continue
        for ch in "XYZ":
            if ch in arg.value.upper():
                axes.add(ch)
    return next(iter(axes)) if len(axes) == 1 else None


def extract_cut_features(source: str) -> list[CutFeature]:
    """Find supported sketch-based cut operations without executing source code."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(f"Синтаксическая ошибка Python в строке {exc.lineno}: {exc.msg}") from exc
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    functions = {
        node.name: node for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }
    cut_nodes = sorted((n for n in calls if _method(n) in CUT_METHODS),
                       key=lambda n: (n.lineno, n.col_offset))
    features: list[CutFeature] = []
    global_profile_ids: dict[int, int] = {}
    next_profile_id = 0
    param_methods = CUT_PROFILE_CALLS
    for node in cut_nodes:
        method = _method(node)
        assignments = _assignments(tree, before=node)
        if method == "cut":
            if not node.args or any(isinstance(a, ast.Starred) for a in node.args):
                continue
            operands = [(arg, "tool") for arg in node.args]
        else:
            if not isinstance(node.func, ast.Attribute):
                continue
            operands = [(node.func.value, "sketch")]
        for operand, kind in operands:
            resolved, names = _resolve_calls(operand, assignments, functions=functions)
            profile_types = sorted({_method(c) for c in resolved if _method(c) in PROFILE_METHODS})
            # A face selector takes precedence over the original Workplane name:
            # faces on an X side create a YZ sketch, etc.
            face_axis = _face_selector_axis(resolved)
            plane = next((p for p, axis in PLANE_NORMAL_AXIS.items() if axis == face_axis), None) if face_axis else None
            if plane is None:
                plane = _explicit_plane(resolved)
            if plane is None:
                continue
            has_sketch = bool(profile_types)
            has_extrusion = any(_method(c) in {"extrude", "cutBlind", "cutThruAll"} for c in resolved) or method in {"cutBlind", "cutThruAll"}
            if not has_sketch or (kind == "tool" and not has_extrusion):
                continue
            profile_calls = [c for c in resolved if _method(c) in param_methods]
            profile_ids: dict[int, int] = {}

            # A helper-returned cutter gets an ID per helper call site, not per
            # profile AST node inside the shared function definition.
            helper_calls = [
                call for call in resolved
                if isinstance(call.func, ast.Name) and call.func.id in functions
            ]
            helper_call = helper_calls[0] if kind == "tool" and helper_calls else None
            helper_profile_id = None
            if helper_call is not None:
                helper_key = id(helper_call)
                if helper_key not in global_profile_ids:
                    global_profile_ids[helper_key] = next_profile_id
                    next_profile_id += 1
                helper_profile_id = global_profile_ids[helper_key]

            # A moveTo/lineTo path is one contour and must be scaled around one
            # common origin, not each point independently.
            path_calls = [c for c in profile_calls if _method(c) in {"moveTo", "lineTo"}]
            if helper_profile_id is not None:
                for call in profile_calls:
                    profile_ids[id(call)] = helper_profile_id
            else:
                for call in profile_calls:
                    if id(call) not in global_profile_ids:
                        global_profile_ids[id(call)] = next_profile_id
                        next_profile_id += 1
                    profile_ids[id(call)] = global_profile_ids[id(call)]
            if path_calls:
                path_id = (
                    helper_profile_id
                    if helper_profile_id is not None
                    else global_profile_ids[id(path_calls[0])]
                )
                for call in path_calls:
                    if helper_profile_id is None:
                        global_profile_ids[id(call)] = path_id
                    profile_ids[id(call)] = path_id
            # Boolean-composed tools must be transformed as one final B-Rep.
            # Scaling child profiles independently changes overlap regions.
            boolean_tool = kind == "tool" and any(
                _method(call) in COMPOSITE_TOOL_METHODS for call in resolved
            )
            generic_tool = kind == "tool" and any(
                _requires_generic_tool_affine(c, _assignments(tree, before=c))
                for c in profile_calls
            )
            if (boolean_tool or generic_tool) and helper_profile_id is None:
                group_id = next_profile_id
                next_profile_id += 1
                for call in profile_calls:
                    global_profile_ids[id(call)] = group_id
                    profile_ids[id(call)] = group_id
            features.append(CutFeature(
                index=len(features), operation=method, plane=plane,
                section_axis=PLANE_NORMAL_AXIS[plane], profile_types=profile_types,
                expression_span=_span(source, operand), line=node.lineno, column=node.col_offset,
                variable_chain=names[:30], parameter_kind=kind,
                profile_calls=profile_calls, profile_ids=profile_ids,
                helper_call=helper_call, boolean_tool=boolean_tool,
            ))

    # CadQuery's hole/cboreHole/cskHole methods perform the boolean cut
    # internally, rather than accepting an explicit tool as cut(tool) does.
    # Their receiver still exposes a workplane/face selector, so we can replace
    # the method call with an equivalent cutEach operation whose cylindrical or
    # countersunk cutter is transformed in local XY while preserving area.
    parents = _parents(tree)
    for node in sorted((n for n in calls if _method(n) in DIRECT_HOLE_METHODS),
                       key=lambda n: (n.lineno, n.col_offset)):
        assignments = _assignments(tree, before=node)
        if not isinstance(node.func, ast.Attribute):
            continue
        ancestor = node
        nested_in_cut = False
        while ancestor in parents:
            ancestor = parents[ancestor]
            if _method(ancestor) in CUT_METHODS:
                nested_in_cut = True
                break
        if nested_in_cut:
            continue
        resolved, names = _resolve_calls(node.func.value, assignments, functions=functions)
        face_axis = _face_selector_axis(resolved)
        plane = next((p for p, axis in PLANE_NORMAL_AXIS.items() if axis == face_axis), None) if face_axis else None
        if plane is None:
            plane = _explicit_plane(resolved)
        if plane is None:
            continue
        pid = next_profile_id
        next_profile_id += 1
        features.append(CutFeature(
            index=len(features), operation=_method(node), plane=plane,
            section_axis=PLANE_NORMAL_AXIS[plane], profile_types=[_method(node)],
            expression_span=_span(source, node), line=node.lineno, column=node.col_offset,
            variable_chain=names[:30], parameter_kind="direct_hole",
            profile_calls=[node], profile_ids={id(node): pid},
        ))
    return features


def inspect_cut_features(source: str) -> dict[str, Any]:
    """Static inventory and safe rewrite feasibility check; never executes source."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {"parse_ok": False, "error": f"Строка {exc.lineno}: {exc.msg}", "optimization_supported": False}
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    feature_counts: dict[str, int] = {}
    for node in calls:
        method = _method(node)
        if method:
            feature_counts[method] = feature_counts.get(method, 0) + 1
    try:
        features = extract_cut_features(source)
        planes = sorted({f.plane for f in features})
        cut_nodes = [n for n in calls if _method(n) in CUT_METHODS]
        cut_features = [f for f in features if f.parameter_kind in {"tool", "sketch"}]
        unresolved_cuts = max(0, len(cut_nodes) - len(cut_features))
        reasons: list[str] = []
        if not features:
            reasons.append("Не найдены вырезы cut(tool), cutBlind() или cutThruAll() с распознаваемым профилем и рабочей плоскостью.")
        if unresolved_cuts:
            reasons.append(f"Не удалось однозначно связать {unresolved_cuts} операцию(и) вырезания с параметризуемым инструментом.")
        if len(planes) > 1:
            reasons.append("Вырезы используют несколько рабочих плоскостей; для общей целевой функции нужно явно задать section_axis.")
        parameterization_error = None
        if features:
            try:
                _parameterize(source, features)
            except Exception as exc:
                parameterization_error = f"{type(exc).__name__}: {exc}"
                reasons.append(parameterization_error)
        special_holes = sorted({m for m in DIRECT_HOLE_METHODS if feature_counts.get(m)})
        supported_direct = sorted({m for f in features for m in f.profile_types if m in DIRECT_HOLE_METHODS})
        unsupported_holes = sorted(set(special_holes) - set(supported_direct))
        if unsupported_holes:
            reasons.append("Обнаружены методы сверления вне распознанной рабочей плоскости: " + ", ".join(unsupported_holes) + ".")
        unsupported_sweeps = sorted({m for m in ("revolve", "loft", "sweep", "shell", "thicken") if feature_counts.get(m)})
        if unsupported_sweeps:
            reasons.append("Обнаружены операции " + ", ".join(unsupported_sweeps) + "; их параметры сохраняются, но не входят в текущий оптимизируемый набор.")
        unique_profiles = {id(call): (feature.profile_ids.get(id(call)), _method(call))
                           for feature in features for call in feature.profile_calls}
        supported = bool(features) and not unresolved_cuts and parameterization_error is None and not unsupported_holes
        return {
            "parse_ok": True,
            "feature_counts": feature_counts,
            "cut_feature_count": len(features),
            "independent_profile_parameter_count": len({item[0] for item in unique_profiles.values()}),
            "cut_features": [f.public() for f in features],
            "profile_types": sorted({p for f in features for p in f.profile_types}),
            "planes": planes,
            "section_axis": PLANE_NORMAL_AXIS[planes[0]] if len(planes) == 1 else None,
            "requires_explicit_section_axis": len(planes) > 1,
            "optimization_supported": supported,
            "support_level": "affine_cut_feature" if supported else "diagnostic_only",
            "reason": " ".join(reasons) if reasons else None,
            "capabilities": [
                "Независимые параметры анизотропной формы для нескольких профилей внутри одного и нескольких cut-инструментов.",
                "Профили: circle, rect, ellipse, slot2D, regular polygon, polyline, spline, прямые moveTo/lineTo/hLine/vLine; arc-based профили в cut(tool) через affine B-Rep; hole/cboreHole/cskHole на явной плоскости.",
                "Операции: cut(tool), cutBlind() и cutThruAll(); прямые hole/cboreHole/cskHole параметризуются как анизотропные сверлильные cutters.",
                "Arc-профили в cut(tool) деформируются целиком через OpenCascade transformGeometry; параметр один на весь cut-инструмент.",
                "Плоскости эскизов XY, XZ и YZ; несколько плоскостей допускаются при явном выборе оси сечения.",
                "Опциональное перемещение целых инструментов cut(tool) при сохранении B-Rep ограничений.",
                "Проверка B-Rep, одного Solid, исходного объёма, внешних габаритов и sampled-clearance в нескольких сечениях.",
            ],
            "diagnostic_only_operations": [
                "hole(), cboreHole(), cskHole() без распознанной Workplane/face-плоскости не оптимизируются.",
                "revolve(), loft(), sweep(), shell(), thicken() в базовой детали остаются неизменными; если их результат используется как cut(tool), сам инструмент может быть деформирован целиком.",
                "rotate(), mirror(), scale() внутри инструмента требуют дополнительного анализа локальной системы координат.",
            ],
            "limits": [
                "Автоматически меняются только явно связанные 2D-профили внутри распознанных cut-инструментов.",
                "Объём материала и внешние габариты фиксируются; число тел должно оставаться равным одному.",
                "Минимальный зазор проверяется по выбранным сечениям, а не как универсальная 3D-проверка толщины каждой стенки.",
                "Цель — средний центральный момент инерции в выбранном направлении; это геометрический proxy, не FEA.",
                "AST-анализ и подтверждение не являются песочницей Python; исполняй только доверенный код локально.",
            ],
        }
    except Exception as exc:
        return {"parse_ok": True, "optimization_supported": False,
                "error": f"{type(exc).__name__}: {exc}", "feature_counts": feature_counts}


def _numeric(node: ast.AST, assignments: dict[str, ast.AST], depth: int = 0) -> float | None:
    if depth > 30:
        return None
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        value = float(node.value)
        return value if math.isfinite(value) else None
    if isinstance(node, ast.Name) and node.id in assignments:
        return _numeric(assignments[node.id], assignments, depth + 1)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _numeric(node.operand, assignments, depth + 1)
        if v is None:
            return None
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp):
        a = _numeric(node.left, assignments, depth + 1)
        b = _numeric(node.right, assignments, depth + 1)
        if a is None or b is None:
            return None
        try:
            if isinstance(node.op, ast.Add): v = a + b
            elif isinstance(node.op, ast.Sub): v = a - b
            elif isinstance(node.op, ast.Mult): v = a * b
            elif isinstance(node.op, ast.Div): v = a / b
            elif isinstance(node.op, ast.Pow) and abs(b) <= 8: v = a ** b
            else: return None
        except (ZeroDivisionError, OverflowError, ValueError):
            return None
        return float(v) if math.isfinite(v) else None
    return None


def _source_slice(source: str, node: ast.AST) -> str:
    a, b = _span(source, node)
    return source[a:b]


def _attribute_span(source: str, node: ast.Call) -> tuple[int, int]:
    if not isinstance(node.func, ast.Attribute):
        raise ValueError("Не удалось определить имя CadQuery-профиля.")
    start, end = _span(source, node.func)
    return end - len(node.func.attr), end


def _point_list(node: ast.AST, assignments: dict[str, ast.AST]) -> list[tuple[ast.AST, ast.AST, float, float]] | None:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    result = []
    for point in node.elts:
        if not isinstance(point, (ast.List, ast.Tuple)) or len(point.elts) != 2:
            return None
        x_node, y_node = point.elts
        x, y = _numeric(x_node, assignments), _numeric(y_node, assignments)
        if x is None or y is None:
            return None
        result.append((x_node, y_node, x, y))
    return result if len(result) >= 3 else None


def _requires_generic_tool_affine(node: ast.Call, assignments: dict[str, ast.AST]) -> bool:
    """Choose whole-tool B-Rep scaling when literal-level edits are unsafe."""
    kind = _method(node)
    if kind in GENERIC_AFFINE_METHODS:
        return True
    if kind == "ellipse":
        angle = _numeric(node.args[2], assignments) if len(node.args) >= 3 else 0.0
        for kw in node.keywords:
            if kw.arg in {"rotation_angle", "rotationAngle"}:
                angle = _numeric(kw.value, assignments)
        return angle is None or abs(angle) > 1e-10
    if kind == "slot2D":
        angle = _numeric(node.args[2], assignments) if len(node.args) >= 3 else 0.0
        for kw in node.keywords:
            if kw.arg == "angle":
                angle = _numeric(kw.value, assignments)
        return angle is None or min(abs(angle % 180.0), abs((angle % 180.0) - 90.0)) > 1e-7
    if kind in {"polyline", "spline"}:
        if not node.args:
            return True
        return _point_list(node.args[0], assignments) is None
    if kind in {"moveTo", "lineTo"}:
        return len(node.args) != 2 or any(_numeric(a, assignments) is None for a in node.args) or bool(node.keywords)
    if kind in {"hLine", "vLine"}:
        return len(node.args) != 1 or _numeric(node.args[0], assignments) is None or bool(node.keywords)
    return False


def _scaled_point_edits(source: str, point_node: ast.AST, sx: str, sy: str,
                        assignments: dict[str, ast.AST]) -> list[tuple[int, int, str]]:
    points = _point_list(point_node, assignments)
    if not points:
        raise ValueError("Для polyline/spline нужны числовые 2D-точки в явном списке.")
    cx = sum(p[2] for p in points) / len(points)
    cy = sum(p[3] for p in points) / len(points)
    edits = []
    for x_node, y_node, x, y in points:
        xs, xe = _span(source, x_node)
        ys, ye = _span(source, y_node)
        edits.append((xs, xe, f"({cx:.15g} + (({_source_slice(source, x_node)}) - ({cx:.15g})) * {sx})"))
        edits.append((ys, ye, f"({cy:.15g} + (({_source_slice(source, y_node)}) - ({cy:.15g})) * {sy})"))
    return edits


def _parameterize(source: str, features: list[CutFeature], *, optimize_positions: bool = False,
    optimize_sizes: bool = False,
) -> str:
    """Rewrite supported sketch profiles with determinant-one affine scaling.

    One independent aspect variable is created per profile (or per connected
    moveTo/lineTo path). This makes multiple holes in the same cut tool
    independently shapeable while preserving each transformed profile's area.
    """
    tree = ast.parse(source)
    assignment_cache: dict[int, dict[str, ast.AST]] = {}

    def assignments_for(node: ast.AST) -> dict[str, ast.AST]:
        key = id(node)
        if key not in assignment_cache:
            assignment_cache[key] = _assignments(tree, before=node)
        return assignment_cache[key]

    edits: list[tuple[int, int, str]] = []
    seen_calls: set[int] = set()
    prefix = [
        "import math",
        "import cadquery as cq",
        "def cadio_direct_hole(wp, kind, args, kwargs, sx, sy):",
        "    from cadquery import Vector, Solid, Matrix",
        "    if not isinstance(wp, cq.Workplane): raise TypeError('Сверлильная операция должна быть вызвана на Workplane')",
        "    allowed = {'hole': {'diameter','depth','clean'}, 'cboreHole': {'diameter','cboreDiameter','cboreDepth','depth','clean'}, 'cskHole': {'diameter','cskDiameter','cskAngle','depth','clean'}}[kind]",
        "    if set(kwargs) - allowed: raise ValueError('Неподдерживаемые параметры сверлильной операции')",
        "    names = {'hole': ['diameter','depth','clean'], 'cboreHole': ['diameter','cboreDiameter','cboreDepth','depth','clean'], 'cskHole': ['diameter','cskDiameter','cskAngle','depth','clean']}[kind]",
        "    if len(args) > len(names): raise ValueError('Слишком много позиционных параметров сверлильной операции')",
        "    values = dict(zip(names, args)); values.update(kwargs)",
        "    if 'diameter' not in values: raise ValueError('Не задан диаметр отверстия')",
        "    diameter = float(values['diameter']); depth = values.get('depth', None); clean = bool(values.get('clean', True))",
        "    if not math.isfinite(diameter) or diameter <= 0: raise ValueError('Диаметр отверстия должен быть положительным')",
        "    if depth is None: depth = wp.largestDimension()",
        "    depth = float(depth)",
        "    if not math.isfinite(depth) or depth <= 0: raise ValueError('Глубина отверстия должна быть положительной')",
        "    # Build exact elliptical cylinders directly, avoiding approximate B-Rep scaling of circular surfaces.",
        "    rx = diameter/2.0*sx; ry = diameter/2.0*sy",
        "    cutter = cq.Workplane('XY').ellipse(rx, ry).extrude(-depth).val()",
        "    if kind == 'cboreHole':",
        "        cb_d = float(values['cboreDiameter']); cb_depth = float(values['cboreDepth'])",
        "        if cb_d <= diameter or cb_depth <= 0 or cb_depth > depth: raise ValueError('Диаметр/глубина counterbore некорректны')",
        "        cb = cq.Workplane('XY').ellipse(cb_d/2.0*sx, cb_d/2.0*sy).extrude(-cb_depth).val()",
        "        cutter = cutter.fuse(cb)",
        "    elif kind == 'cskHole':",
        "        csk_d = float(values['cskDiameter']); csk_angle = float(values['cskAngle'])",
        "        if csk_d <= diameter or not 0 < csk_angle < 180: raise ValueError('Параметры countersink некорректны')",
        "        h = (csk_d/2.0) / math.tan(math.radians(csk_angle/2.0))",
        "        # A tiny finite tip makes a robust elliptical frustum; its removed volume is negligible and bounded.",
        "        tiny = max(1e-7, min(csk_d*1e-6, 1e-4))",
        "        cone = cq.Workplane('XY').ellipse(csk_d/2.0*sx, csk_d/2.0*sy).workplane(offset=-h).ellipse(tiny*sx, tiny*sy).loft(combine=True).val()",
        "        cutter = cutter.fuse(cone)",
        "    return wp.cutEach(lambda loc: cutter.moved(loc), True, clean)",
        "def cadio_affine_cut_tool(tool, aspect_log, plane_name='XY', size_log=0.0):",
        "    from cadquery import Matrix, Vector",
        "    sx = math.exp(float(size_log) + float(aspect_log)); sy = math.exp(float(size_log) - float(aspect_log))",
        "    if isinstance(tool, cq.Workplane):",
        "        vals = tool.vals(); plane = tool.plane",
        "    elif isinstance(tool, cq.Shape): vals = [tool]; plane = cq.Plane.named(plane_name)",
        "    else: raise TypeError('cut tool должен быть Workplane или Shape')",
        "    if not vals: raise ValueError('Пустой cut-инструмент')",
        "    shape = vals[0] if len(vals)==1 else cq.Compound.makeCompound(vals)",
        "    bb = shape.BoundingBox(); bc = Vector((bb.xmin+bb.xmax)/2, (bb.ymin+bb.ymax)/2, (bb.zmin+bb.zmax)/2)",
        "    origin = plane.origin; xd = plane.xDir; yd = plane.yDir; delta = bc.sub(origin)",
        "    anchor = origin.add(xd.multiply(delta.dot(xd))).add(yd.multiply(delta.dot(yd)))",
        "    xv = (float(xd.x), float(xd.y), float(xd.z)); yv = (float(yd.x), float(yd.y), float(yd.z))",
        "    av = [[(1.0 if i==j else 0.0) + (sx-1.0)*xv[i]*xv[j] + (sy-1.0)*yv[i]*yv[j] for j in range(3)] for i in range(3)]",
        "    ac = (float(anchor.x), float(anchor.y), float(anchor.z))",
        "    trans = [ac[i] - sum(av[i][j]*ac[j] for j in range(3)) for i in range(3)]",
        "    mat = Matrix([[av[i][0],av[i][1],av[i][2],trans[i]] for i in range(3)] + [[0,0,0,1]])",
        "    return shape.transformGeometry(mat)",
        "def cadio_regular_polygon(wp, n, diameter, sx, sy, circumscribed=False):",
        "    n = int(n)",
        "    if n < 3 or n > 256: raise ValueError('polygon(): число сторон должно быть от 3 до 256')",
        "    angle = 2.0 * math.pi / n",
        "    radius = float(diameter) / 2.0",
        "    if circumscribed: radius /= math.cos(angle / 2.0)",
        "    offset = angle / 2.0 if circumscribed else 0.0",
        "    pts = [(radius * math.cos(angle*i + offset) * sx, radius * math.sin(angle*i + offset) * sy) for i in range(n)]",
        "    return wp.polyline(pts).close()",
    ]

    for feature in features:
        if feature.parameter_kind == "direct_hole":
            node = feature.profile_calls[0]
            if not isinstance(node.func, ast.Attribute):
                raise ValueError(f"Не удалось параметризовать {feature.operation}() в строке {node.lineno}.")
            if optimize_positions:
                raise ValueError("Перемещение центров hole/cboreHole/cskHole пока не поддерживается; размеры можно оптимизировать.")
            pid = feature.profile_ids[id(node)]
            if optimize_sizes:
                sx, sy = f"math.exp(cadio_size_{pid} + cadio_aspect_{pid})", f"math.exp(cadio_size_{pid} - cadio_aspect_{pid})"
            else:
                sx, sy = f"math.exp(cadio_aspect_{pid})", f"math.exp(-cadio_aspect_{pid})"
            receiver = _source_slice(source, node.func.value)
            args_src = "(" + ", ".join(_source_slice(source, a) for a in node.args) + ("," if len(node.args) == 1 else "") + ")"
            kwargs_src = "{" + ", ".join(f"{kw.arg!r}: ({_source_slice(source, kw.value)})" for kw in node.keywords if kw.arg is not None) + "}"
            if any(kw.arg is None for kw in node.keywords):
                raise ValueError(f"Распаковка **kwargs в {feature.operation}() не поддерживается.")
            a, b = _span(source, node)
            edits.append((a, b, f"cadio_direct_hole(({receiver}), {feature.operation!r}, {args_src}, {kwargs_src}, {sx}, {sy})"))
            continue

        # A helper may be called from several cut sites while its function
        # body contains only one shared profile AST node. Transform the
        # returned cutter at each call site so each instance has its own ID.
        if feature.helper_call is not None:
            if feature.parameter_kind != "tool" or not feature.profile_ids:
                raise ValueError("Helper-based sketch cutters cannot yet be independently parameterized.")
            pid = next(iter(feature.profile_ids.values()))
            a, b = feature.expression_span
            if optimize_positions:
                edits.append((a, a, "cadio_affine_cut_tool(cadio_translate_tool(("))
                size_arg = f", cadio_size_{pid}" if optimize_sizes else ""
                edits.append((b, b, f"), cadio_shift_u_{feature.index}, cadio_shift_v_{feature.index}, {feature.plane!r}), cadio_aspect_{pid}, {feature.plane!r}{size_arg})"))
            else:
                edits.append((a, a, "cadio_affine_cut_tool(("))
                size_arg = f", cadio_size_{pid}" if optimize_sizes else ""
                edits.append((b, b, f"), cadio_aspect_{pid}, {feature.plane!r}{size_arg})"))
            seen_calls.update(id(c) for c in feature.profile_calls)
            continue

        # Arc/polar paths are transformed as one complete cutter B-Rep. This
        # retains all generated arcs and tangent constraints instead of trying
        # to approximate them by manually editing a few endpoint coordinates.
        generic_calls = [c for c in feature.profile_calls if _requires_generic_tool_affine(c, assignments_for(c))]
        if generic_calls or feature.boolean_tool:
            if feature.parameter_kind != "tool":
                raise ValueError("Boolean-composed and arc-based cutters currently require cut(tool).")
            pid = next(iter(feature.profile_ids.values()), None)
            if pid is None:
                raise ValueError("Could not assign a parameter to the complete Boolean cutter.")
            a, b = feature.expression_span
            if optimize_positions:
                edits.append((a, a, "cadio_affine_cut_tool(cadio_translate_tool(("))
                size_arg = f", cadio_size_{pid}" if optimize_sizes else ""
                edits.append((b, b, f"), cadio_shift_u_{feature.index}, cadio_shift_v_{feature.index}, {feature.plane!r}), cadio_aspect_{pid}, {feature.plane!r}{size_arg})"))
            else:
                edits.append((a, a, "cadio_affine_cut_tool(("))
                size_arg = f", cadio_size_{pid}" if optimize_sizes else ""
                edits.append((b, b, f"), cadio_aspect_{pid}, {feature.plane!r}{size_arg})"))
            # The whole tool is one independent parameter, so no child profile
            # literals are edited individually.
            seen_calls.update(id(c) for c in feature.profile_calls)
            continue

        # The set of moveTo/lineTo calls describes one path. Its points must
        # share one scaling centre, otherwise each point would remain fixed.
        path_calls = [c for c in feature.profile_calls if _method(c) in {"moveTo", "lineTo"}]
        processed_path = False
        for node in feature.profile_calls:
            if id(node) in seen_calls:
                continue
            seen_calls.add(id(node))
            kind = _method(node)
            assignments = assignments_for(node)
            profile_id = feature.profile_ids.get(id(node))
            if profile_id is None:
                raise ValueError(f"Не удалось назначить параметр профилю {kind} в строке {node.lineno}.")
            if optimize_sizes:
                sx, sy = f"math.exp(cadio_size_{profile_id} + cadio_aspect_{profile_id})", f"math.exp(cadio_size_{profile_id} - cadio_aspect_{profile_id})"
            else:
                sx, sy = f"math.exp(cadio_aspect_{profile_id})", f"math.exp(-cadio_aspect_{profile_id})"

            if kind in {"moveTo", "lineTo"}:
                if processed_path:
                    continue
                processed_path = True
                point_nodes: list[tuple[ast.AST, ast.AST, float, float]] = []
                seen_calls.update(id(path_node) for path_node in path_calls)
                for path_node in path_calls:
                    if len(path_node.args) != 2 or path_node.keywords:
                        raise ValueError(f"{_method(path_node)}() в строке {path_node.lineno}: нужны ровно два числовых координатных аргумента.")
                    x_node, y_node = path_node.args
                    x, y = _numeric(x_node, assignments), _numeric(y_node, assignments)
                    if x is None or y is None:
                        raise ValueError(f"{_method(path_node)}() в строке {path_node.lineno}: координаты должны быть числовыми литералами или простыми числовыми присваиваниями.")
                    point_nodes.append((x_node, y_node, x, y))
                cx = sum(p[2] for p in point_nodes) / len(point_nodes)
                cy = sum(p[3] for p in point_nodes) / len(point_nodes)
                for x_node, y_node, _, _ in point_nodes:
                    xs, xe = _span(source, x_node); ys, ye = _span(source, y_node)
                    edits.append((xs, xe, f"({cx:.15g} + (({_source_slice(source, x_node)}) - ({cx:.15g})) * {sx})"))
                    edits.append((ys, ye, f"({cy:.15g} + (({_source_slice(source, y_node)}) - ({cy:.15g})) * {sy})"))
                continue

            if kind == "circle":
                if len(node.args) != 1 or node.keywords:
                    raise ValueError(f"circle() в строке {node.lineno}: поддерживается один радиус без дополнительных аргументов.")
                radius = _source_slice(source, node.args[0])
                ms, me = _attribute_span(source, node)
                edits.append((ms, me, "ellipse"))
                a, b = _span(source, node.args[0])
                edits.append((a, b, f"(({radius}) * {sx})"))
                close = _span(source, node)[1] - 1
                edits.append((close, close, f", (({radius}) * {sy})"))

            elif kind == "rect":
                if len(node.args) != 2:
                    raise ValueError(f"rect() в строке {node.lineno}: поддерживаются ширина и высота.")
                for kw in node.keywords:
                    if kw.arg == "forConstruction" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                        continue
                    if kw.arg == "centered" and isinstance(kw.value, ast.Constant) and type(kw.value.value) is bool:
                        continue
                    raise ValueError(f"rect() в строке {node.lineno}: keyword {kw.arg} пока не поддерживается.")
                if len(node.args) > 2:
                    raise ValueError(f"rect() в строке {node.lineno}: лишние позиционные аргументы.")
                for arg, factor in zip(node.args, (sx, sy)):
                    a, b = _span(source, arg); old = _source_slice(source, arg)
                    edits.append((a, b, f"(({old}) * {factor})"))

            elif kind == "ellipse":
                if len(node.args) not in {2, 3}:
                    raise ValueError(f"ellipse() в строке {node.lineno}: нужны два радиуса и необязательный нулевой угол.")
                if len(node.args) == 3:
                    rotation = _numeric(node.args[2], assignments)
                    if rotation is None or abs(rotation) > 1e-10:
                        raise ValueError(f"ellipse() в строке {node.lineno}: повёрнутые эллипсы пока не преобразуются анизотропно.")
                for kw in node.keywords:
                    if kw.arg in {"rotation_angle", "rotationAngle"} and _numeric(kw.value, assignments) == 0:
                        continue
                    raise ValueError(f"ellipse() в строке {node.lineno}: keyword {kw.arg} не поддерживается или задаёт поворот.")
                for arg, factor in zip(node.args[:2], (sx, sy)):
                    a, b = _span(source, arg); old = _source_slice(source, arg)
                    edits.append((a, b, f"(({old}) * {factor})"))

            elif kind == "slot2D":
                if len(node.args) not in {2, 3}:
                    raise ValueError(f"slot2D() в строке {node.lineno}: нужны длина, диаметр и необязательный угол.")
                length_expr = _source_slice(source, node.args[0])
                diameter_expr = _source_slice(source, node.args[1])
                angle = _numeric(node.args[2], assignments) if len(node.args) == 3 else 0.0
                for kw in node.keywords:
                    if kw.arg == "angle":
                        angle = _numeric(kw.value, assignments)
                    elif kw.arg == "forConstruction" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                        continue
                    else:
                        raise ValueError(f"slot2D() в строке {node.lineno}: keyword {kw.arg} не поддерживается.")
                if angle is None or min(abs((angle % 180.0)), abs((angle % 180.0) - 90.0)) > 1e-7:
                    raise ValueError(f"slot2D() в строке {node.lineno}: поддерживаются углы 0/180 и 90 градусов.")
                if optimize_sizes:
                    along_scale = sy if abs(angle % 180.0 - 90.0) < 1e-7 else sx
                    diameter_scale = sx if abs(angle % 180.0 - 90.0) < 1e-7 else sy
                    new_d = f"(({diameter_expr}) * ({diameter_scale}))"
                    new_l = f"(({length_expr}) * ({along_scale}))"
                else:
                    diameter_scale = sx if abs(angle % 180.0 - 90.0) < 1e-7 else sy
                    new_d = f"(({diameter_expr}) * {diameter_scale})"
                    area = f"((({length_expr}) - ({diameter_expr})) * ({diameter_expr}) + math.pi * ({diameter_expr})**2 / 4.0)"
                    new_l = f"((({area}) - math.pi * ({new_d})**2 / 4.0) / ({new_d}) + ({new_d}))"
                a, b = _span(source, node.args[0]); edits.append((a, b, new_l))
                a, b = _span(source, node.args[1]); edits.append((a, b, new_d))

            elif kind == "polygon":
                if len(node.args) != 2:
                    raise ValueError(f"polygon() в строке {node.lineno}: поддерживаются число сторон и диаметр.")
                if any(kw.arg not in {"circumscribed", "forConstruction"} for kw in node.keywords):
                    raise ValueError(f"polygon() в строке {node.lineno}: неподдерживаемые keyword-аргументы.")
                circ = "False"
                for kw in node.keywords:
                    if kw.arg == "forConstruction" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        raise ValueError("polygon(forConstruction=True) не является режущей геометрией.")
                    if kw.arg == "circumscribed":
                        if not isinstance(kw.value, ast.Constant) or type(kw.value.value) is not bool:
                            raise ValueError("polygon(circumscribed=...) должен быть логическим литералом.")
                        circ = repr(kw.value.value)
                recv_src = _source_slice(source, node.func.value)
                n_src, d_src = (_source_slice(source, a) for a in node.args)
                a, b = _span(source, node)
                edits.append((a, b, f"cadio_regular_polygon(({recv_src}), {n_src}, {d_src}, {sx}, {sy}, {circ})"))

            elif kind in {"polyline", "spline"}:
                if not node.args:
                    raise ValueError(f"{kind}() в строке {node.lineno} требует список точек.")
                if kind == "spline":
                    if len(node.args) != 1:
                        raise ValueError(f"spline() в строке {node.lineno}: поддерживается один список точек без касательных и параметров.")
                    for kw in node.keywords:
                        if kw.arg == "periodic" and isinstance(kw.value, ast.Constant) and type(kw.value.value) is bool:
                            continue
                        raise ValueError(f"spline() в строке {node.lineno}: keyword {kw.arg} пока не поддерживается.")
                if kind == "polyline":
                    if len(node.args) > 3:
                        raise ValueError(f"polyline() в строке {node.lineno}: лишние позиционные аргументы.")
                    for flag in node.args[1:]:
                        if not isinstance(flag, ast.Constant) or flag.value is not False:
                            raise ValueError(f"polyline() в строке {node.lineno}: forConstruction/includeCurrent должны быть False.")
                    for kw in node.keywords:
                        if kw.arg not in {"forConstruction", "includeCurrent"} or not isinstance(kw.value, ast.Constant) or kw.value.value is not False:
                            raise ValueError(f"polyline() в строке {node.lineno}: неподдерживаемый или включённый флаг {kw.arg}.")
                edits.extend(_scaled_point_edits(source, node.args[0], sx, sy, assignments))

            elif kind in {"hLine", "vLine"}:
                if len(node.args) != 1 or node.keywords:
                    raise ValueError(f"{kind}() в строке {node.lineno}: поддерживается один числовой размер.")
                arg = node.args[0]; old = _source_slice(source, arg)
                factor = sx if kind == "hLine" else sy
                a, b = _span(source, arg)
                edits.append((a, b, f"(({old}) * {factor})"))

            else:
                raise ValueError(f"Профиль/операция {kind} в строке {node.lineno} распознаётся, но пока не имеет безопасной параметризации.")

    if optimize_positions:
        for feature in features:
            if feature.parameter_kind != "tool":
                raise ValueError("Оптимизация положения через cutBlind/cutThruAll не поддерживается; отключи optimize_positions.")
            # Generic affine tools are already wrapped together with translation
            # above. Literal-rewritten tools receive a separate outer wrapper.
            if feature.helper_call is not None or feature.boolean_tool or any(
                _requires_generic_tool_affine(c, assignments_for(c))
                for c in feature.profile_calls
            ):
                continue
            a, b = feature.expression_span
            i = feature.index
            edits.append((a, a, "cadio_translate_tool(("))
            edits.append((b, b, f"), cadio_shift_u_{i}, cadio_shift_v_{i}, {feature.plane!r})"))

    result = source
    for start, end, replacement in sorted(edits, key=lambda item: (item[0], item[1]), reverse=True):
        result = result[:start] + replacement + result[end:]
    helper = "\n".join(prefix) + "\n"
    if optimize_positions:
        helper += """
def cadio_translate_tool(tool, du, dv, plane_name='XY'):
    if isinstance(tool, cq.Workplane):
        vals = tool.vals()
        plane = tool.plane
    elif isinstance(tool, cq.Shape):
        vals = [tool]
        plane = cq.Plane.named(plane_name)
    else:
        raise TypeError('cut tool должен быть CadQuery Workplane или Shape')
    if not vals:
        raise ValueError('Пустой инструмент вырезания')
    shape = vals[0] if len(vals) == 1 else cq.Compound.makeCompound(vals)
    vector = plane.xDir.multiply(float(du)).add(plane.yDir.multiply(float(dv)))
    return shape.translate(vector)
"""
    # Keep module docstrings and `from __future__` imports at the front.
    insertion = 0
    for statement in tree.body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, (ast.Str, ast.Constant)) and isinstance(getattr(statement.value, "value", None), str):
            insertion = _span(source, statement)[1]
            continue
        if isinstance(statement, ast.ImportFrom) and statement.module == "__future__":
            insertion = _span(source, statement)[1]
            continue
        break
    return result[:insertion] + "\n\n" + helper + "\n" + result[insertion:]


def _execute(code: str, params: dict[str, float] | None = None, *, validate_shape: bool = True):
    import cadquery as cq
    namespace = {"cq": cq, "math": math, "np": np}
    namespace.update(params or {})
    exec(compile(code, "<cadio-universal-model>", "exec"), namespace, namespace)
    obj = next((namespace[k] for k in ("result", "part", "model") if namespace.get(k) is not None), None)
    if obj is None:
        raise ValueError("Не найдена итоговая переменная result, part или model.")
    if isinstance(obj, cq.Workplane):
        values = obj.vals()
        if not values:
            raise ValueError("Итоговый Workplane пуст.")
        obj = values[0] if len(values) == 1 else cq.Compound.makeCompound(values)
    if not isinstance(obj, cq.Shape):
        raise ValueError("Итоговый объект не является CadQuery Shape.")
    if validate_shape:
        if not obj.isValid():
            raise ValueError("CadQuery построил невалидную B-Rep геометрию.")
        if not obj.Solids():
            raise ValueError("Итоговая геометрия не содержит твёрдых тел.")
    return obj


def _wire_distance(wire_a, wire_b, *, deflection_mm: float = 0.02) -> float:
    """Conservative distance between two planar wires.

    Curves are sampled with the same deflection bound as before. Segment
    distances are evaluated exactly, but a 3-D KD-tree prunes segment pairs:
    two segments cannot be closer than the distance between their midpoints
    minus both half-lengths. This preserves the conservative lower bound while
    avoiding the old O(N*M) Python loop for every contour pair.
    """
    import numpy as np
    from scipy.spatial import cKDTree

    def segments(wire):
        starts = []
        ends = []
        for edge in wire.Edges():
            points, _ = edge.sample(float(deflection_mm))
            coords = np.asarray(
                [(float(p.x), float(p.y), float(p.z)) for p in points],
                dtype=float,
            )
            if edge.IsClosed() and len(coords) > 1:
                coords = np.vstack((coords, coords[0]))
            if len(coords) < 2:
                vertices = edge.Vertices()
                coords = np.asarray(
                    [(float(v.Center().x), float(v.Center().y), float(v.Center().z))
                     for v in vertices],
                    dtype=float,
                )
            if len(coords) >= 2:
                starts.extend(coords[:-1])
                ends.extend(coords[1:])
        if not starts:
            raise ValueError("Не удалось дискретизировать контур для проверки зазора.")
        return np.asarray(starts, dtype=float), np.asarray(ends, dtype=float)

    start_a, end_a = segments(wire_a)
    start_b, end_b = segments(wire_b)
    center_a = (start_a + end_a) * 0.5
    center_b = (start_b + end_b) * 0.5
    radius_a = np.linalg.norm(end_a - start_a, axis=1) * 0.5
    radius_b = np.linalg.norm(end_b - start_b, axis=1) * 0.5

    def segment_distance(p0, p1, q0, q1):
        # Closest points between two finite 3-D segments (including parallel
        # and degenerate cases).
        u = p1 - p0
        v = q1 - q0
        w = p0 - q0
        a = float(np.dot(u, u))
        b = float(np.dot(u, v))
        c = float(np.dot(v, v))
        d = float(np.dot(u, w))
        e = float(np.dot(v, w))
        eps = 1e-14
        if a <= eps and c <= eps:
            return float(np.linalg.norm(p0 - q0))
        if a <= eps:
            t = min(1.0, max(0.0, e / c))
            return float(np.linalg.norm(p0 - (q0 + t * v)))
        if c <= eps:
            s = min(1.0, max(0.0, -d / a))
            return float(np.linalg.norm((p0 + s * u) - q0))
        denom = a * c - b * b
        s = 0.0 if denom <= eps else min(1.0, max(0.0, (b * e - c * d) / denom))
        t = (b * s + e) / c
        if t < 0.0:
            t = 0.0
            s = min(1.0, max(0.0, -d / a))
        elif t > 1.0:
            t = 1.0
            s = min(1.0, max(0.0, (b - d) / a))
        return float(np.linalg.norm((p0 + s * u) - (q0 + t * v)))

    best = math.inf
    pair_count = int(len(start_a) * len(start_b))

    # For modest contours the vectorization/KD-tree setup costs more than a
    # direct loop. Keep the low-overhead exact path for <= 100k segment pairs;
    # switch to spatial pruning only for genuinely large contour pairs.
    if pair_count <= 100_000:
        for p0, p1 in zip(start_a, end_a):
            for q0, q1 in zip(start_b, end_b):
                distance = segment_distance(p0, p1, q0, q1)
                if distance < best:
                    best = distance
                    if best <= 1e-12:
                        return 0.0
        return max(0.0, float(best) - 2.0 * float(deflection_mm))

    tree = cKDTree(center_b)
    max_radius_b = float(np.max(radius_b))

    # Establish a finite upper bound using the nearest midpoint of each A
    # segment. A nearest midpoint is only a seed; the radius search below
    # still checks every pair that could improve the current exact distance.
    nearest_indices = tree.query(center_a, k=1)[1]
    for index_a, index_b in enumerate(nearest_indices):
        distance = segment_distance(
            start_a[index_a], end_a[index_a],
            start_b[int(index_b)], end_b[int(index_b)],
        )
        if distance < best:
            best = distance
            if best <= 1e-12:
                return 0.0

    # A pair can improve best only if its midpoint distance is less than
    # best + half_length(A) + half_length(B). Using max_radius_b in the KD-tree
    # query is conservative; the per-pair bound removes the remaining extras.
    for index_a in np.argsort(radius_a):
        search_radius = best + float(radius_a[index_a]) + max_radius_b + 1e-12
        candidates = tree.query_ball_point(center_a[index_a], search_radius)
        for index_b in candidates:
            center_distance = float(np.linalg.norm(center_a[index_a] - center_b[index_b]))
            if center_distance - radius_a[index_a] - radius_b[index_b] >= best:
                continue
            distance = segment_distance(
                start_a[index_a], end_a[index_a],
                start_b[index_b], end_b[index_b],
            )
            if distance < best:
                best = distance
                if best <= 1e-12:
                    return 0.0

    # Each sampled curve is within deflection_mm of its source curve. Subtract
    # both deviations so the returned clearance never overstates wall size.
    return max(0.0, float(best) - 2.0 * float(deflection_mm))

def _classify_section_wires(wires, *, measure_clearance: bool = True,
                            build_regions: bool = True):
    """Classify nested loops, optionally skipping work not needed at a station.

    Objective-only stations need material regions but no wire distances.
    Clearance-only stations need nesting and distances but not constructed
    material faces. The default retains the original full behavior for callers
    outside the optimizer.
    """
    import cadquery as cq
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.TopAbs import TopAbs_State
    from OCP.gp import gp_Pnt

    if not wires:
        raise ValueError("Сечение не содержит замкнутых контуров.")
    items = []
    for i, wire in enumerate(wires):
        face = cq.Face.makeFromWires(wire)
        area = abs(float(face.Area()))
        vertices = wire.Vertices()
        if not vertices or area <= 1e-10:
            raise ValueError("Найден некорректный или пустой контур сечения.")
        point = vertices[0].Center()
        items.append({"index": i, "wire": wire, "face": face, "area": area,
                      "point": point, "parent": None, "depth": 0})
    items.sort(key=lambda item: item["area"], reverse=True)
    for child_pos in range(1, len(items)):
        child = items[child_pos]
        containing = []
        for parent_pos in range(child_pos):
            parent = items[parent_pos]
            state = BRepClass_FaceClassifier(
                parent["face"].wrapped,
                gp_Pnt(float(child["point"].x), float(child["point"].y), float(child["point"].z)),
                1e-7,
            ).State()
            if state == TopAbs_State.TopAbs_ON:
                raise ValueError("Контуры сечения касаются; толщину стенки нельзя подтвердить.")
            if state == TopAbs_State.TopAbs_IN:
                containing.append(parent)
        if containing:
            child["parent"] = min(containing, key=lambda item: item["area"])

    def depth(item, seen=None):
        seen = set() if seen is None else seen
        if item["parent"] is None:
            return 0
        if id(item) in seen:
            raise ValueError("Обнаружена циклическая вложенность контуров.")
        seen.add(id(item))
        return 1 + depth(item["parent"], seen)

    for item in items:
        item["depth"] = depth(item)

    regions = []
    if build_regions:
        for item in items:
            if item["depth"] % 2 == 0:
                holes = [child["wire"] for child in items
                         if child["parent"] is item and child["depth"] == item["depth"] + 1]
                regions.append(cq.Face.makeFromWires(item["wire"], holes))

    if not measure_clearance:
        return regions, None

    clearances = []
    distance_cache = {}

    def cached_distance(a, b):
        key = tuple(sorted((a["index"], b["index"])))
        if key not in distance_cache:
            distance_cache[key] = _wire_distance(a["wire"], b["wire"])
        return distance_cache[key]

    for item in items:
        if item["depth"] % 2 == 1 and item["parent"] is not None:
            parent_distance = cached_distance(item, item["parent"])
            clearances.append(parent_distance)
            siblings = [
                other for other in items
                if other is not item
                and other["parent"] is item["parent"]
                and other["depth"] == item["depth"]
                and other["index"] > item["index"]
            ]
            for other in siblings:
                distance = cached_distance(item, other)
                # Touching contours form one connected cavity boundary.
                if distance > 1e-7:
                    clearances.append(distance)

    return regions, (min(clearances) if clearances else None)

def _section_measure_detailed(
    shape, section_axis: str, bending_axis: str, *, stations: int = 5,
    clearance_stations: int | None = None,
) -> SectionMeasurement:
    return measure_sections_detailed(
        shape, section_axis, bending_axis,
        stations=stations, clearance_stations=clearance_stations,
        classify_section_wires=_classify_section_wires,
        axis_vector=AXIS_VECTOR, axis_index=AXIS_INDEX,
    )


def _section_measure(
    shape, section_axis: str, bending_axis: str, *, stations: int = 5,
    clearance_stations: int | None = None,
) -> tuple[float, list[dict[str, float]], float | None]:
    """Backward-compatible tuple API; incomplete objective stations fail closed."""
    measurement = _section_measure_detailed(
        shape, section_axis, bending_axis,
        stations=stations, clearance_stations=clearance_stations,
    )
    if measurement.inertia_mm4 is None:
        raise ValueError(
            "Objective section coverage is incomplete: "
            f"{dict(measurement.objective_coverage)}"
        )
    return measurement.inertia_mm4, list(measurement.objective_records), measurement.minimum_clearance_mm


def _bbox_tuple(shape):
    b = shape.BoundingBox()
    return (float(b.xmin), float(b.xmax), float(b.ymin), float(b.ymax), float(b.zmin), float(b.zmax))


def optimize_cut_features(source: str, out_dir: str | Path, *, bending_axis: str,
                          section_axis: str | None = None,
                          min_wall_mm: float = 2.0, optimize_positions: bool = False,
                          steps: int = 80, max_aspect_ratio: float = 2.0,
                          objective_stations: int = 5, clearance_stations: int = 21, seed: int = 42,
                          require_single_solid: bool = True,
                          volume_tolerance: float = 5e-4,
                          max_profile_parameters: int = 32,
                          restarts: int = 3,
    optimize_sizes: bool = False,
    max_size_scale: float = 1.5,
    max_volume_change_percent: float = 0.0,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
                          diagnose_3d_thickness: bool = False,
                          thickness_max_samples: int = 2048,
) -> dict[str, Any]:
    """Optimize shape variables in sketch-derived cut profiles on real B-Reps.

    Supported profile families are circles (converted to equal-area ellipses),
    rectangles, axis-aligned slots, ellipses, regular polygons, closed polyline
    paths, interpolation splines, and explicit moveTo/lineTo paths. Multiple
    profiles in one tool receive independent aspect parameters. The tool may
    belong to a complex part: all surrounding union/fillet/chamfer/base-solid
    operations remain in the original CadQuery program.

    In legacy mode each profile uses a determinant-one aspect transform and
    preserves nominal profile area. In size mode, every recognized profile has
    independent isotropic-size and aspect variables; the real B-Rep volume is
    bounded by max_volume_change_percent. Every candidate is rebuilt from the
    original source and checked for B-Rep validity, bbox, solid count and
    sampled wall clearance. The objective is a sampled mean central section
    second moment, not a load-specific FEA result.
    """
    import cadquery as cq
    started = time.perf_counter()
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Исходный CadQuery-код пуст.")
    if not math.isfinite(float(min_wall_mm)) or min_wall_mm < 0:
        raise ValueError("min_wall_mm должен быть конечным неотрицательным числом.")
    if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 500:
        raise ValueError("steps должен быть целым числом в диапазоне 1..500.")
    if isinstance(restarts, bool) or not isinstance(restarts, int) or not 1 <= restarts <= 10:
        raise ValueError("restarts must be an integer in range 1..10.")
    if not math.isfinite(float(max_aspect_ratio)) or not 1.0 < max_aspect_ratio <= 5.0:
        raise ValueError("max_aspect_ratio должен быть в диапазоне (1, 5].")
    if isinstance(objective_stations, bool) or not isinstance(objective_stations, int) or not 3 <= objective_stations <= 21:
        raise ValueError("objective_stations должен быть целым числом в диапазоне 3..21.")
    if isinstance(clearance_stations, bool) or not isinstance(clearance_stations, int) or not 3 <= clearance_stations <= 101:
        raise ValueError("clearance_stations должен быть целым числом в диапазоне 3..101.")
    if not math.isfinite(float(volume_tolerance)) or not 0 < volume_tolerance <= 1e-2:
        raise ValueError("volume_tolerance должен быть в диапазоне (0, 0.01].")
    if not math.isfinite(float(max_size_scale)) or not 1.0 < max_size_scale <= 3.0:
        raise ValueError("max_size_scale должен быть в диапазоне (1, 3].")
    if not math.isfinite(float(max_volume_change_percent)) or not 0.0 <= max_volume_change_percent <= 25.0:
        raise ValueError("max_volume_change_percent должен быть в диапазоне [0, 25].")
    if not isinstance(diagnose_3d_thickness, bool):
        raise ValueError("diagnose_3d_thickness must be bool.")
    if isinstance(thickness_max_samples, bool) or not isinstance(thickness_max_samples, int) or not 1 <= thickness_max_samples <= 50000:
        raise ValueError("thickness_max_samples must be an integer in 1..50000.")
    effective_volume_tolerance = (max_volume_change_percent / 100.0) if optimize_sizes and max_volume_change_percent > 0 else volume_tolerance

    features = extract_cut_features(source)
    if not features:
        raise ValueError("Не найдены параметризуемые cut(tool), cutBlind() или cutThruAll().")
    planes = sorted({feature.plane for feature in features})
    if section_axis is None:
        if len(planes) != 1:
            raise ValueError("Вырезы лежат в разных плоскостях. Для общей цели явно задай section_axis=X/Y/Z.")
        section_axis = PLANE_NORMAL_AXIS[planes[0]]
    section_axis = section_axis.upper()
    if section_axis not in {"X", "Y", "Z"}:
        raise ValueError("section_axis должен быть X, Y или Z.")
    bending_axis = bending_axis.upper()
    if bending_axis not in {"X", "Y", "Z"} or bending_axis == section_axis:
        raise ValueError(f"bending_axis должен быть одной из осей {sorted(set('XYZ') - {section_axis})}.")
    if optimize_positions and any(feature.parameter_kind != "tool" for feature in features):
        raise ValueError("Оптимизация положения поддерживается только для cut(tool); для cutBlind/cutThruAll отключи optimize_positions.")

    profile_specs: dict[int, dict[str, Any]] = {}
    for feature in features:
        for call in feature.profile_calls:
            pid = feature.profile_ids[id(call)]
            item = profile_specs.setdefault(pid, {
                "profile_id": pid, "kind": _method(call), "line": call.lineno,
                "feature_ids": set(),
            })
            item["feature_ids"].add(feature.index)
    profile_ids = sorted(profile_specs)
    if not profile_ids:
        raise ValueError("В распознанных вырезах нет профилей, которые можно параметризовать.")
    if len(profile_ids) > max_profile_parameters:
        raise ValueError(f"Обнаружено {len(profile_ids)} независимых профилей; текущий лимит {max_profile_parameters}. Разбей модель на несколько задач или увеличь лимит осознанно.")

    diagnostics = {
        "execute_calls": 0,
        "execute_seconds": 0.0,
        "section_calls": 0,
        "section_seconds": 0.0,
        "evaluate_calls": 0,
        "cache_hits": 0,
        "optimizer_seconds": 0.0,
        "export_seconds": 0.0,
        "validation_seconds": 0.0,
    }

    def notify_progress(phase: str, **details: Any) -> None:
        if not callable(progress_callback):
            return
        try:
            progress_callback({"phase": phase, **details})
        except Exception:
            # Progress reporting must never interrupt a geometry evaluation.
            pass

    notify_progress("baseline_started", message="Проверка исходной B-Rep и начальных сечений.")

    def timed_execute(code, params=None):
        diagnostics["execute_calls"] += 1
        t = time.perf_counter()
        try:
            return _execute(code, params, validate_shape=False)
        finally:
            diagnostics["execute_seconds"] += time.perf_counter() - t

    def timed_section(shape):
        diagnostics["section_calls"] += 1
        t = time.perf_counter()
        try:
            return _section_measure_detailed(
                shape, section_axis, bending_axis,
                stations=objective_stations,
                clearance_stations=clearance_stations,
            )
        finally:
            diagnostics["section_seconds"] += time.perf_counter() - t

    # Fail early during static rewrite validation. No Python model execution is
    # performed before the user calls this optimizer explicitly.
    parameterized = _parameterize(source, features, optimize_positions=optimize_positions, optimize_sizes=optimize_sizes)
    original_shape = timed_execute(source)
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    validation_started = time.perf_counter()
    initial_brep_result = build_brep_integrity_result(
        original_shape, expected_solids=1 if require_single_solid else None,
    )
    diagnostics["validation_seconds"] += time.perf_counter() - validation_started
    if initial_brep_result.status.value != "passed":
        initial_validation = brep_only_validation_report(
            initial_brep_result, metadata={"stage": "baseline_brep_gate"},
        )
        (out / "initial.py").write_text(source, encoding="utf-8")
        (out / "validation_initial.json").write_text(
            json.dumps(initial_validation.to_dict(), ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        (out / "validation_history.jsonl").write_text("", encoding="utf-8")
        raise ValueError("Исходная модель не прошла B-Rep integrity: " + json.dumps(initial_validation.to_dict(), ensure_ascii=False))
    original_bbox = _bbox_tuple(original_shape)
    bbox_max_dimension = max(original_bbox[1]-original_bbox[0], original_bbox[3]-original_bbox[2], original_bbox[5]-original_bbox[4])
    # OpenCascade may report tiny bounding-box overshoots around trimmed
    # splines/fillets after affine transformation. Keep a strict absolute cap.
    bbox_tolerance_mm = min(0.05, max(2e-4, bbox_max_dimension * 2.5e-4))
    original_volume = float(original_shape.Volume())
    if not math.isfinite(original_volume) or original_volume <= 0:
        raise ValueError("Исходная модель имеет некорректный объём.")
    initial_measurement = timed_section(original_shape)
    initial_inertia, initial_sections, initial_clearance = initial_measurement
    validation_started = time.perf_counter()
    initial_validation = build_candidate_validation_report(
        original_shape, original_shape, initial_measurement,
        expected_solids=1 if require_single_solid else None,
        max_relative_volume_change=effective_volume_tolerance,
        max_bbox_delta_mm=bbox_tolerance_mm,
        minimum_clearance_mm=min_wall_mm,
        metadata={"stage": "baseline", "engine": "legacy_universal"},
        brep_result=initial_brep_result,
    )
    diagnostics["validation_seconds"] += time.perf_counter() - validation_started
    (out / "initial.py").write_text(source, encoding="utf-8")
    (out / "validation_initial.json").write_text(
        json.dumps(initial_validation.to_dict(), ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    (out / "validation_history.jsonl").write_text("", encoding="utf-8")
    notify_progress(
        "baseline_complete",
        initial_clearance_mm=initial_clearance,
        validation_status=initial_validation.status.value,
        candidate_status=initial_validation.candidate_status.value,
        execute_seconds=diagnostics["execute_seconds"],
        section_seconds=diagnostics["section_seconds"],
    )
    if initial_validation.candidate_status.value != "passed":
        raise ValueError(
            "Исходная модель не прошла обязательную инженерную валидацию: "
            + json.dumps(initial_validation.to_dict(), ensure_ascii=False)
        )


    n_profiles = len(profile_ids)
    n_positions = len(features) if optimize_positions else 0
    profile_vars_per = 2 if optimize_sizes else 1
    n_vars = profile_vars_per * n_profiles + 2 * n_positions
    bounds: list[tuple[float, float]] = []
    for _ in profile_ids:
        if optimize_sizes:
            bounds.append((-math.log(max_size_scale), math.log(max_size_scale)))
        bounds.append((-math.log(max_aspect_ratio), math.log(max_aspect_ratio)))
    bbox_size = [original_bbox[1] - original_bbox[0], original_bbox[3] - original_bbox[2], original_bbox[5] - original_bbox[4]]
    plane_axes = {"XY": (0, 1), "XZ": (0, 2), "YZ": (1, 2)}
    if optimize_positions:
        for feature in features:
            u_axis, v_axis = plane_axes.get(feature.plane, (0, 1))
            u_limit = max(0.5, bbox_size[u_axis] * 0.12)
            v_limit = max(0.5, bbox_size[v_axis] * 0.12)
            bounds.extend([(-u_limit, u_limit), (-v_limit, v_limit)])
    x0 = np.zeros(n_vars, dtype=float)
    rng = np.random.default_rng(seed)

    history: list[dict[str, Any]] = []
    def persist_validation_history(row: dict[str, Any]) -> None:
        payload = {key: row.get(key) for key in ("evaluation", "loss", "valid", "error", "inertia_mm4", "clearance_mm", "measurement_data", "build_seconds", "section_measurement_seconds", "validation_seconds", "validation_report", "profile_parameters", "cut_tool_positions")}
        with (out / "validation_history.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n")
    cache: dict[tuple[float, ...], tuple[float, dict[str, Any] | None]] = {}
    evaluations = 0
    invalid_loss = 1e8
    penalty_weight = 2e3

    def decode(x: np.ndarray) -> tuple[dict[str, float], list[dict[str, Any]], list[dict[str, Any]]]:
        params: dict[str, float] = {}
        profile_rows: list[dict[str, Any]] = []
        position_rows: list[dict[str, Any]] = []
        cursor = 0
        for pid in profile_ids:
            size_log = float(x[cursor]) if optimize_sizes else 0.0
            if optimize_sizes:
                cursor += 1
                params[f"cadio_size_{pid}"] = size_log
            aspect = float(x[cursor]); cursor += 1
            params[f"cadio_aspect_{pid}"] = aspect
            scale_u = math.exp(size_log + aspect)
            scale_v = math.exp(size_log - aspect)
            spec = profile_specs[pid]
            profile_rows.append({
                "profile_id": pid, "profile_type": spec["kind"], "source_line": spec["line"],
                "feature_ids": sorted(spec["feature_ids"]), "size_log": size_log,
                "size_scale": math.exp(size_log), "aspect_log": aspect,
                "scale_u": scale_u, "scale_v": scale_v,
            })
        for feature in features:
            du = float(x[cursor]) if optimize_positions else 0.0
            if optimize_positions: cursor += 1
            dv = float(x[cursor]) if optimize_positions else 0.0
            if optimize_positions: cursor += 1
            params[f"cadio_shift_u_{feature.index}"] = du
            params[f"cadio_shift_v_{feature.index}"] = dv
            if optimize_positions:
                position_rows.append({"feature_id": feature.index, "plane": feature.plane,
                                      "shift_u_mm": du, "shift_v_mm": dv})
        return params, profile_rows, position_rows

    def evaluate(x: np.ndarray) -> tuple[float, dict[str, Any] | None]:
        nonlocal evaluations
        diagnostics["evaluate_calls"] += 1
        candidate_x = np.asarray(x, dtype=float)
        key = tuple(np.round(candidate_x, 10).tolist())
        if key in cache:
            diagnostics["cache_hits"] += 1
            return cache[key]
        evaluations += 1
        notify_progress(
            "candidate_started",
            evaluations=evaluations,
            evaluation_budget=maxfun,
            cache_hits=diagnostics["cache_hits"],
        )
        params, profile_rows, position_rows = decode(candidate_x)
        validation_report = None
        candidate_build_seconds = 0.0
        candidate_section_seconds = 0.0
        candidate_validation_seconds = 0.0
        try:
            candidate_build_started = time.perf_counter()
            candidate = timed_execute(parameterized, params)
            candidate_build_seconds = time.perf_counter() - candidate_build_started
            validation_started = time.perf_counter()
            candidate_brep_result = build_brep_integrity_result(
                candidate, expected_solids=1 if require_single_solid else None,
            )
            candidate_validation_seconds += time.perf_counter() - validation_started
            if candidate_brep_result.status.value != "passed":
                validation_report = brep_only_validation_report(
                    candidate_brep_result,
                    metadata={"stage": "candidate_brep_gate", "evaluation": evaluations},
                )
                diagnostics["validation_seconds"] += candidate_validation_seconds
                raise CandidateValidationError(validation_report)
            candidate_section_started = time.perf_counter()
            measurement = timed_section(candidate)
            candidate_section_seconds = time.perf_counter() - candidate_section_started
            validation_started = time.perf_counter()
            validation_report = build_candidate_validation_report(
                candidate, original_shape, measurement,
                expected_solids=1 if require_single_solid else None,
                max_relative_volume_change=effective_volume_tolerance,
                max_bbox_delta_mm=bbox_tolerance_mm,
                minimum_clearance_mm=min_wall_mm,
                metadata={"stage": "candidate", "evaluation": evaluations},
                brep_result=candidate_brep_result,
            )
            candidate_validation_seconds += time.perf_counter() - validation_started
            diagnostics["validation_seconds"] += candidate_validation_seconds
            if validation_report.candidate_status.value != "passed":
                raise CandidateValidationError(validation_report)
            inertia, section_records, clearance = measurement
            if inertia is None or not math.isfinite(inertia) or inertia <= 0:
                raise CandidateValidationError(validation_report)
            violation = max(0.0, min_wall_mm - clearance) if clearance is not None else 0.0
            loss = -(inertia / max(initial_inertia, 1.0))
            record = {
                "inertia_mm4": inertia, "clearance_mm": clearance,
                "clearance_samples_mm": list(measurement.clearance_samples_mm),
                "objective_coverage": dict(measurement.objective_coverage),
                "clearance_coverage": dict(measurement.clearance_coverage),
                "measurement_data": measurement.to_dict(),
                "validation_report": validation_report.to_dict(),
                "build_seconds": candidate_build_seconds,
                "section_measurement_seconds": candidate_section_seconds,
                "validation_seconds": candidate_validation_seconds,
                "volume_mm3": float(candidate.Volume()),
                "volume_change_percent": (float(candidate.Volume()) / original_volume - 1.0) * 100.0,
                "bbox_mm": _bbox_tuple(candidate), "section_records": section_records,
                "profile_parameters": profile_rows, "cut_tool_positions": position_rows,
                "constraint_violation_mm": violation, "valid": True,
            }
            history.append({"evaluation": evaluations, "loss": loss, **record})
            persist_validation_history(history[-1])
            result = (float(loss), record)
        except CandidateValidationError as exc:
            validation_report = exc.report
            error = str(exc)
            result = (invalid_loss, {
                "valid": False, "error": error,
                "validation_report": validation_report.to_dict(),
                "profile_parameters": profile_rows, "cut_tool_positions": position_rows,
            })
            history.append({"evaluation": evaluations, "loss": invalid_loss, "valid": False,
                           "error": error, "validation_report": validation_report.to_dict(),
                           "build_seconds": candidate_build_seconds,
                           "section_measurement_seconds": candidate_section_seconds,
                           "validation_seconds": candidate_validation_seconds,
                           "profile_parameters": profile_rows, "cut_tool_positions": position_rows})
            persist_validation_history(history[-1])
        except Exception as exc:
            validation_report = inconclusive_candidate_report(
                f"{type(exc).__name__}: {exc}", metadata={"stage": "candidate", "evaluation": evaluations}
            )
            error = f"{type(exc).__name__}: {exc}"
            result = (invalid_loss, {
                "valid": False, "error": error,
                "validation_report": validation_report.to_dict(),
                "profile_parameters": profile_rows, "cut_tool_positions": position_rows,
            })
            history.append({"evaluation": evaluations, "loss": invalid_loss, "valid": False,
                           "error": error, "validation_report": validation_report.to_dict(),
                           "build_seconds": candidate_build_seconds,
                           "section_measurement_seconds": candidate_section_seconds,
                           "validation_seconds": candidate_validation_seconds,
                           "profile_parameters": profile_rows, "cut_tool_positions": position_rows})
            persist_validation_history(history[-1])
        cache[key] = result
        notify_progress(
            "candidate",
            evaluations=evaluations,
            evaluation_budget=maxfun,
            cache_hits=diagnostics["cache_hits"],
            validation_status=(validation_report.status.value if validation_report else "inconclusive"),
            candidate_status=(validation_report.candidate_status.value if validation_report else "inconclusive"),
            execute_seconds=diagnostics["execute_seconds"],
            section_seconds=diagnostics["section_seconds"],
            validation_seconds=diagnostics["validation_seconds"],
        )
        return result


    def objective(x: np.ndarray) -> float:
        return evaluate(x)[0]

    maxfun = min(2500, max(100, steps * max(2, n_vars + 1)))
    finite_difference_step = 1e-3
    notify_progress(
        "search_started",
        evaluation_budget=maxfun,
        variable_count=n_vars,
        profile_count=n_profiles,
        restart_count=restarts,
    )

    # Evaluate the original design first; it remains a valid fallback.
    evaluate(x0)

    per_start_maxfun = max(1, (maxfun - 1) // restarts)
    optimizer_runs = []

    optimizer_started = time.perf_counter()
    for run_index in range(restarts):
        if run_index == 0:
            start_x = np.asarray(x0, dtype=float)
        else:
            lower = np.asarray([item[0] for item in bounds], dtype=float)
            upper = np.asarray([item[1] for item in bounds], dtype=float)
            start_x = rng.uniform(lower, upper)

        run_start_evaluations = evaluations
        notify_progress(
            "optimizer_run",
            run_index=run_index + 1,
            restart_count=restarts,
            evaluations=evaluations,
            evaluation_budget=maxfun,
        )
        opt_run = minimize(
            objective, start_x, method="L-BFGS-B", bounds=bounds,
            options={
                "maxiter": int(steps),
                "maxfun": int(per_start_maxfun),
                "ftol": 1e-9,
                "maxls": 20,
                "eps": finite_difference_step,
            },
        )
        evaluate(np.asarray(opt_run.x, dtype=float))
        optimizer_runs.append({
            "run": run_index + 1,
            "success": bool(opt_run.success),
            "message": str(opt_run.message),
            "iterations": int(getattr(opt_run, "nit", 0)),
            "function_evaluations": evaluations - run_start_evaluations,
            "start_loss": float(objective(start_x)),
            "end_loss": float(objective(np.asarray(opt_run.x, dtype=float))),
        })

    diagnostics["optimizer_seconds"] = time.perf_counter() - optimizer_started

    feasible = [
        (value[0], value[1])
        for value in cache.values()
        if value[1]
        and value[1].get("valid")
        and value[1].get("constraint_violation_mm", math.inf) <= 1e-5
    ]
    if not feasible:
        errors = [item.get("error") for item in history if item.get("error")]
        raise RuntimeError(
            "No feasible optimization candidate was found. Recent errors: "
            + "; ".join(errors[-3:])
        )
    best_loss, best_record = min(feasible, key=lambda item: item[0])
    notify_progress(
        "final_validation",
        evaluations=evaluations,
        evaluation_budget=maxfun,
        section_seconds=diagnostics["section_seconds"],
    )

    best_params: dict[str, float] = {}
    for row in best_record["profile_parameters"]:
        if optimize_sizes:
            best_params[f"cadio_size_{row['profile_id']}"] = row["size_log"]
        best_params[f"cadio_aspect_{row['profile_id']}"] = row["aspect_log"]
    for row in best_record["cut_tool_positions"]:
        best_params[f"cadio_shift_u_{row['feature_id']}"] = row["shift_u_mm"]
        best_params[f"cadio_shift_v_{row['feature_id']}"] = row["shift_v_mm"]
    out = Path(out_dir).resolve(); out.mkdir(parents=True, exist_ok=True)
    (out / "initial.py").write_text(source, encoding="utf-8")
    best_tree = ast.parse(parameterized)
    source_lines = parameterized.splitlines(keepends=True)
    line_offsets = []
    offset = 0
    for line in source_lines:
        line_offsets.append(offset)
        offset += len(line)
    param_edits = []
    for node in ast.walk(best_tree):
        if isinstance(node, ast.Name) and node.id in best_params and isinstance(node.ctx, ast.Load):
            original_line = source_lines[node.lineno - 1]
            char_column = len(original_line.encode("utf-8")[:node.col_offset].decode("utf-8"))
            start = line_offsets[node.lineno - 1] + char_column
            end = start + len(node.id)
            param_edits.append((start, end, repr(float(best_params[node.id]))))
    best_source = parameterized
    for start, end, replacement in sorted(param_edits, key=lambda item: item[0], reverse=True):
        best_source = best_source[:start] + replacement + best_source[end:]
    compile(best_source, str(out / "best.py"), "exec")
    (out / "best.py").write_text(best_source, encoding="utf-8")
    saved_best_source = (out / "best.py").read_text(encoding="utf-8")
    compile(saved_best_source, str(out / "best.py"), "exec")
    best_shape = timed_execute(saved_best_source)
    validation_started = time.perf_counter()
    best_brep_result = build_brep_integrity_result(
        best_shape, expected_solids=1 if require_single_solid else None,
    )
    diagnostics["validation_seconds"] += time.perf_counter() - validation_started
    if best_brep_result.status.value != "passed":
        final_validation = brep_only_validation_report(best_brep_result, metadata={"stage": "final_saved_best_py_brep_gate"})
        (out / "validation_final.json").write_text(json.dumps(final_validation.to_dict(), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        raise RuntimeError("Saved best.py failed final B-Rep integrity: " + json.dumps(final_validation.to_dict(), ensure_ascii=False))
    best_measurement = timed_section(best_shape)
    best_inertia, best_sections, best_clearance = best_measurement
    validation_started = time.perf_counter()
    final_validation = build_candidate_validation_report(
        best_shape, original_shape, best_measurement,
        expected_solids=1 if require_single_solid else None,
        max_relative_volume_change=effective_volume_tolerance,
        max_bbox_delta_mm=bbox_tolerance_mm, minimum_clearance_mm=min_wall_mm,
        metadata={"stage": "final_saved_best_py"},
        brep_result=best_brep_result,
    )
    final_validation = append_validation_check(final_validation, saved_best_rebuild_check(
        best_record["measurement_data"], best_measurement,
        reference_volume_mm3=float(best_record["volume_mm3"]),
        rebuilt_volume_mm3=float(best_shape.Volume()),
        reference_bbox_mm=best_record["bbox_mm"], rebuilt_bbox_mm=_bbox_tuple(best_shape),
        volume_relative_tolerance=1e-8, bbox_tolerance_mm=max(1e-7, bbox_tolerance_mm * 1e-3),
    ))
    diagnostics["validation_seconds"] += time.perf_counter() - validation_started
    (out / "validation_final.json").write_text(json.dumps(final_validation.to_dict(), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    if final_validation.candidate_status.value != "passed":
        raise RuntimeError("Saved best.py failed final engineering validation: " + json.dumps(final_validation.to_dict(), ensure_ascii=False))
    best_volume = float(best_shape.Volume())
    best_volume_error = abs(best_volume - original_volume) / max(abs(original_volume), 1.0)
    final_bbox = _bbox_tuple(best_shape)
    final_bbox_error = max(abs(a - b) for a, b in zip(final_bbox, original_bbox))

    if diagnose_3d_thickness:
        validation_started = time.perf_counter()
        notify_progress("validation_started", validation="experimental_3d_thickness")
        from cadio.validation import ThicknessOptions, analyze_cadquery_shape
        try:
            thickness_report = analyze_cadquery_shape(
                best_shape, options=ThicknessOptions(
                    max_samples=thickness_max_samples, minimum_wall_mm=min_wall_mm,
                ),
            )
            final_validation = append_thickness_diagnostic(final_validation, thickness_report)
        except Exception as thickness_exc:
            from cadio.validation import ValidationCheckResult, ValidationStatus
            diagnostic_result = ValidationCheckResult(
                "wall_thickness_3d", ValidationStatus.INCONCLUSIVE,
                f"3D thickness diagnostic could not complete: {type(thickness_exc).__name__}: {thickness_exc}",
                details={"reason": "diagnostic_exception", "exception_type": type(thickness_exc).__name__},
                required=False,
            )
            final_validation = append_validation_check(final_validation, diagnostic_result)
        thickness_violation = final_validation.candidate_status.value == "failed"
        diagnostics["validation_seconds"] += time.perf_counter() - validation_started
    else:
        thickness_violation = False
    (out / "validation_final.json").write_text(json.dumps(final_validation.to_dict(), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    with (out / "validation_history.jsonl").open("w", encoding="utf-8") as validation_history_file:
        for validation_row in history:
            if "validation_report" in validation_row:
                validation_history_file.write(json.dumps({
                    "evaluation": validation_row.get("evaluation"),
                    "loss": validation_row.get("loss"),
                    "valid": validation_row.get("valid", False),
                    "error": validation_row.get("error"),
                    "inertia_mm4": validation_row.get("inertia_mm4"),
                    "clearance_mm": validation_row.get("clearance_mm"),
                    "measurement_data": validation_row.get("measurement_data"),
                    "candidate_status": (validation_row.get("validation_report") or {}).get("candidate_status"),
                    "build_seconds": validation_row.get("build_seconds"),
                    "section_measurement_seconds": validation_row.get("section_measurement_seconds"),
                    "validation_seconds": validation_row.get("validation_seconds"),
                    "validation_report": validation_row["validation_report"],
                    "profile_parameters": validation_row.get("profile_parameters", []),
                    "cut_tool_positions": validation_row.get("cut_tool_positions", []),
                }, ensure_ascii=False, allow_nan=False) + "\n")
    notify_progress("validation_complete", candidate_status=final_validation.candidate_status.value)
    if thickness_violation:
        raise RuntimeError("Experimental 3D thickness sampling found a confirmed violation: " + json.dumps(thickness_report.to_dict(), ensure_ascii=False))
    notify_progress("export_started", evaluations=evaluations)
    export_started = time.perf_counter()
    cq.exporters.export(original_shape, str(out / "initial.step"))
    cq.exporters.export(best_shape, str(out / "best.step"))
    cq.exporters.export(original_shape, str(out / "initial.stl"))
    cq.exporters.export(best_shape, str(out / "best.stl"))
    diagnostics["export_seconds"] = time.perf_counter() - export_started
    with (out / "history.csv").open("w", newline="", encoding="utf-8") as f:
        flat_rows = []
        for item in history:
            flat_rows.append({
                "evaluation": item.get("evaluation"), "loss": item.get("loss"),
                "valid": item.get("valid"), "inertia_mm4": item.get("inertia_mm4"),
                "clearance_mm": item.get("clearance_mm"), "volume_mm3": item.get("volume_mm3"),
                "error": item.get("error"),
                "profile_parameters_json": json.dumps(item.get("profile_parameters", []), ensure_ascii=False),
                "cut_tool_positions_json": json.dumps(item.get("cut_tool_positions", []), ensure_ascii=False),
            })
        writer = csv.DictWriter(f, fieldnames=list(flat_rows[0].keys()))
        writer.writeheader(); writer.writerows(flat_rows)

    final_clearance = None if best_clearance is None or math.isinf(best_clearance) else best_clearance
    report = {
        "cadio_version": "0.5.1",
        "engine": "constrained_size_and_shape_cut_feature_optimizer",
        "source_features": [feature.public() for feature in features],
        "settings": {
            "bending_axis": bending_axis, "section_axis": section_axis, "source_planes": planes,
            "min_wall_mm": min_wall_mm, "optimize_sizes": optimize_sizes, "max_size_scale": max_size_scale, "max_volume_change_percent": max_volume_change_percent, "preserve_volume": effective_volume_tolerance <= volume_tolerance, "volume_constraint_mode": "numerical_preservation" if effective_volume_tolerance <= volume_tolerance else "bounded_change", "volume_tolerance_percent": effective_volume_tolerance * 100.0,
            "bbox_tolerance_mm": bbox_tolerance_mm,
            "optimize_positions": optimize_positions, "steps": steps,
            "max_axis_scale": max_aspect_ratio, "objective_stations": objective_stations,
            "clearance_stations": clearance_stations,
            "optimizer": "L-BFGS-B", "seed": seed, "max_function_evaluations": maxfun,
            "finite_difference_step": finite_difference_step,
        },
        "initial": {
            "volume_mm3": original_volume, "bbox_mm": original_bbox,
            "mean_section_inertia_mm4": initial_inertia,
            "minimum_sampled_clearance_mm": initial_clearance,
            "section_stations": initial_sections,
        },
        "optimized": {
            "volume_mm3": best_volume, "volume_change_percent": (best_volume / original_volume - 1.0) * 100.0,
            "bbox_mm": final_bbox, "bbox_max_deviation_mm": final_bbox_error, "mean_section_inertia_mm4": best_inertia,
            "minimum_sampled_clearance_mm": final_clearance, "section_stations": best_sections,
            "profile_parameters": best_record["profile_parameters"],
            "cut_tool_positions": best_record["cut_tool_positions"],
        },
        "relative_improvement_percent": (best_inertia / initial_inertia - 1.0) * 100.0,
        "volume_change_percent": (best_volume / original_volume - 1.0) * 100.0,
        "minimum_clearance_satisfied": (min_wall_mm <= 0 or (final_clearance is not None and final_clearance >= min_wall_mm - 1e-5)),
        "valid_brep": bool(best_shape.isValid()),
        "solid_count": len(best_shape.Solids()),
        "optimizer": {
            "method": "L-BFGS-B",
            "success": any(run["success"] for run in optimizer_runs),
            "restarts": restarts,
            "seed": seed,
            "evaluation_budget": maxfun,
            "function_evaluations": int(evaluations),
            "iterations": sum(run["iterations"] for run in optimizer_runs),
            "runs": optimizer_runs,
            "independent_profile_parameters": n_profiles,
            "cut_operations": len(features),
        },
        "runtime_seconds": time.perf_counter() - started,
        "diagnostics": {
            **diagnostics,
            "unique_evaluations": int(evaluations),
            "average_execute_seconds": (
                diagnostics["execute_seconds"] / diagnostics["execute_calls"]
                if diagnostics["execute_calls"] else 0.0
            ),
            "average_section_seconds": (
                diagnostics["section_seconds"] / diagnostics["section_calls"]
                if diagnostics["section_calls"] else 0.0
            ),
        },
        "outputs": {name: str(out / name) for name in
                    ("initial.py", "best.py", "initial.step", "best.step", "initial.stl", "best.stl", "history.csv", "validation_initial.json", "validation_final.json", "validation_history.jsonl")},
        "validation": {
            "status": final_validation.status.value,
            "candidate_status": final_validation.candidate_status.value,
            "initial": initial_validation.to_dict(),
            "final": final_validation.to_dict(),
            "objective_coverage": best_measurement.objective_coverage,
            "clearance_coverage": best_measurement.clearance_coverage,
            "thickness_diagnostic_requested": diagnose_3d_thickness,
        },
        "engineering_note": "Оптимизируется средний центральный момент инерции по нескольким сечениям. Это геометрический proxy; нагрузки, напряжения, прогиб, устойчивость и усталость не рассчитываются.",
    }
    (out / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    notify_progress(
        "completed",
        evaluations=evaluations,
        evaluation_budget=maxfun,
        runtime_seconds=report["runtime_seconds"],
        execute_seconds=diagnostics["execute_seconds"],
        section_seconds=diagnostics["section_seconds"],
        export_seconds=diagnostics["export_seconds"],
    )
    return report


def interpret_universal_prompt(prompt: str, default_axis: str = "X") -> dict[str, Any]:
    """Conservative prompt parser for the currently implemented geometry objective.

    It only maps maximization of a central area moment of inertia to an axis and
    extracts a numeric minimum-wall request. Any strength/FEA, mass-changing or
    outer-envelope-changing request is returned as unsupported, never silently
    translated into an inertia-only task.
    """
    import re

    text = (prompt or "").strip()
    low = text.lower().replace("ё", "е")
    axis = str(default_axis).upper()
    unsupported: list[str] = []
    warnings: list[str] = []

    axis_mentions = set(re.findall(r"\bi\s*_?\s*([xyz])\b", low))
    machine_objective = bool(re.search(r"\bmaximi[sz]e_i_?[xyz]\b", low))
    axis_mentions.update(re.findall(r"\bmaximi[sz]e_i_?([xyz])\b", low))
    for match in re.finditer(r"(?:ось|axis)\s*([xyz])\b|(?:по|относительно)\s+(?:горизонтальной\s+)?оси\s+([xyz])\b", low):
        axis_mentions.update(x for x in match.groups() if x)
    if len(axis_mentions) > 1:
        unsupported.append("В промпте указано несколько осей цели; укажи одну ось X, Y или Z.")
    elif axis_mentions:
        axis = next(iter(axis_mentions)).upper()
    if axis not in {"X", "Y", "Z"}:
        unsupported.append("Ось изгиба должна быть X, Y или Z.")
        axis = "X"

    asks_minimize_inertia = bool(re.search(
        r"(?:минимизир\w*|уменьш\w*|сниз\w*|reduce|minimi[sz]e)[^.!?\n]{0,80}(?:момент\w*\s+инерци|\bi\s*_?[xyz]\b|изгибн\w*\s+жестк)", low))
    asks_maximize_inertia = bool(re.search(
        r"(?:максимизир\w*|увелич\w*|повыс\w*|улучш\w*|maximi[sz]e|increase|improv\w*)[^.!?\n]{0,100}(?:момент\w*\s+инерци|\bi\s*_?[xyz]\b|изгибн\w*\s+жестк|bending\s+stiffness)", low))
    asks_maximize_inertia = asks_maximize_inertia or machine_objective
    mentions_inertia_or_stiffness = bool(re.search(r"момент\w*\s+инерци|\bi\s*_?[xyz]\b|изгибн\w*\s+жестк|bending\s+stiffness", low))
    if asks_minimize_inertia:
        unsupported.append("Текущая универсальная геометрическая цель поддерживает максимизацию, а не минимизацию момента инерции.")
    elif not asks_maximize_inertia and not mentions_inertia_or_stiffness:
        unsupported.append("Нужно явно запросить максимизацию момента инерции Ix/Iy/Iz или изгибной жёсткости.")
    elif mentions_inertia_or_stiffness and not asks_maximize_inertia:
        # A simple declarative request without an explicit verb is ambiguous.
        if not re.search(r"(?:максимум|наибольш\w*|maximize|maximum)", low):
            warnings.append("Цель интерпретирована как максимизация центрального момента инерции; проверь выбранную ось.")

    if re.search(r"напряжен|stress|деформац|прогиб|deflection|buckling|устойчивост|усталост|fatigue|коэффициент\s+запаса|safety\s+factor|fea", low):
        unsupported.append("Запрошен расчёт прочности/FEA (напряжения, прогиб, устойчивость или усталость); в CADio нет подключённого решателя FEA.")
    outer_change = re.search(r"(?:измен|мен|увелич|уменьш|оптимизир)[^.!?\n]{0,70}(?:внешн\w*\s+(?:габарит|контур|размер)|длин\w*\s+(?:детал|балк)|внешн\w*\s+форм)", low)
    if outer_change:
        context = low[max(0, outer_change.start() - 24):outer_change.end()]
        preserved = bool(re.search(r"(?:\u043d\u0435\s+(?:\u043c\u0435\u043d\w*|\u0438\u0437\u043c\u0435\u043d\w*|\u0442\u0440\u043e\u0433\w*)|\u0441\u043e\u0445\u0440\u0430\u043d\w*|\u043e\u0441\u0442\u0430\u0432\w*\s+\u0431\u0435\u0437\s+\u0438\u0437\u043c\u0435\u043d\w*)", context))
        if not preserved:
            unsupported.append("Запрошено изменение внешней формы, габаритов или длины; универсальное ядро меняет только распознанные профили cut-инструментов.")
    if re.search(r"(?:измен|мен|увелич|уменьш|добав|удал)[^.!?\n]{0,60}(?:количеств\w*\s+(?:отверст|полост)|числ\w*\s+(?:отверст|полост))", low):
        unsupported.append("Изменение количества отверстий/полостей не входит в текущую параметризацию; число операций остаётся фиксированным.")
    if re.search(r"(?:измен|разрешить|допустить|менять)[^.!?\n]{0,60}(?:массу|объ[её]м|количеств\w*\s+материал)", low):
        unsupported.append("Запрошено изменение массы/объёма материала; текущий оптимизатор проверяет сохранение объёма в пределах допуска.")

    wall_match = re.search(
        r"(?:минимальн\w*\s+)?(?:толщин\w*\s*(?:стенк\w*|перемычк\w*)|min[ _-]?wall)\D{0,35}(\d+(?:[.,]\d+)?)\s*(?:мм|mm)?|"
        r"(\d+(?:[.,]\d+)?)\s*(?:мм|mm)\s*(?:минимальн\w*\s*)?(?:толщин\w*\s*)?(?:стенк\w*|перемычк\w*)", low)
    min_wall = 2.0
    if wall_match:
        raw = next((g for g in wall_match.groups() if g), None)
        if raw is not None:
            min_wall = float(raw.replace(",", "."))
    else:
        warnings.append("Минимальный зазор принят равным 2 мм по умолчанию.")
    if not math.isfinite(min_wall) or not 0 <= min_wall <= 100:
        unsupported.append("Минимальная толщина стенки должна быть в диапазоне 0–100 мм.")
        min_wall = 2.0

    return {
        "objective": f"maximize_I{axis}",
        "bending_axis": axis,
        "preserve_volume": True,
        "preserve_outer_bounds": True,
        "min_wall_mm": min_wall,
        "supported": not unsupported,
        "unsupported_requirements": unsupported,
        "warnings": warnings,
        "source_prompt": text,
        "objective_note": "Максимизируется средний центральный момент инерции на выбранных сечениях; это не расчёт напряжений или прогиба.",
    }
