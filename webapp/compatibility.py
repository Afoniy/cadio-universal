from __future__ import annotations

import ast
from collections import defaultdict
from typing import Any

PROFILE_METHODS = {
    "circle", "rect", "slot2D", "ellipse", "polygon",
    "polyline", "spline", "ellipseArc", "threePointArc", "lineTo", "moveTo",
}
CORE_PROFILE_METHODS = {"circle", "rect", "slot2D", "ellipse", "polygon"}
CUT_METHODS = {"cut", "cutBlind", "cutThruAll"}
BOOLEAN_METHODS = {"cut", "cutBlind", "cutThruAll", "union", "intersect", "add", "combine"}
GEOMETRY_METHODS = {
    "extrude", "revolve", "sweep", "loft", "fillet", "chamfer", "shell",
    "thicken", "mirror", "rotate", "translate", "scale", "union", "intersect",
    "cut", "cutBlind", "cutThruAll", "close", "wire", "face", "vertices", "edges",
}
PLANE_NORMALS = {"XY": "Z", "YZ": "X", "XZ": "Y"}

# This is a conservative pre-flight filter for a LOCAL workbench. It is not a
# sandbox and must never be described as making arbitrary Python code safe.
BLOCKED_MODULES = {
    "os", "sys", "subprocess", "socket", "pathlib", "shutil", "ctypes",
    "multiprocessing", "threading", "importlib", "pickle", "shelve",
    "requests", "urllib", "http", "ftplib", "telnetlib", "webbrowser",
    "builtins", "runpy", "code", "pdb", "traceback", "resource",
}
BLOCKED_CALLS = {
    "eval", "exec", "compile", "open", "input", "__import__", "breakpoint",
    "getattr", "setattr", "delattr", "globals", "locals", "vars",
}
BLOCKED_ATTRIBUTES = {
    "__class__", "__base__", "__globals__", "__code__", "__subclasses__",
    "__mro__", "__bases__", "__getattribute__", "__dict__", "__import__",
}
MAX_SOURCE_BYTES = 200_000
MAX_AST_NODES = 30_000
MAX_ALIAS_DEPTH = 80


def method_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def validate_source(source: str) -> None:
    """Apply conservative static checks before local execution.

    IMPORTANT: Python AST checks cannot sandbox Python. Only run trusted model
    code, preferably in a disposable OS/container sandbox for public workloads.
    """
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Код модели пуст.")
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError(f"Код модели превышает лимит {MAX_SOURCE_BYTES} байт.")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(f"Синтаксическая ошибка Python в строке {exc.lineno}: {exc.msg}") from exc

    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_AST_NODES:
        raise ValueError(f"Слишком сложный Python-код: более {MAX_AST_NODES} AST-узлов.")

    for node in nodes:
        if isinstance(node, ast.Name) and node.id == "__builtins__":
            raise ValueError("Доступ к __builtins__ заблокирован предварительным фильтром.")
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in BLOCKED_MODULES:
                    raise ValueError(f"Импорт модуля '{root}' заблокирован предварительным фильтром.")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in BLOCKED_MODULES:
                raise ValueError(f"Импорт модуля '{root}' заблокирован предварительным фильтром.")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_CALLS:
                raise ValueError(f"Вызов '{node.func.id}()' заблокирован предварительным фильтром.")
            if isinstance(node.func, ast.Attribute) and node.func.attr in BLOCKED_ATTRIBUTES:
                raise ValueError(f"Доступ к атрибуту '{node.func.attr}' заблокирован предварительным фильтром.")
        elif isinstance(node, ast.Attribute) and node.attr in BLOCKED_ATTRIBUTES:
            raise ValueError(f"Доступ к атрибуту '{node.attr}' заблокирован предварительным фильтром.")


def _assignment_map(tree: ast.AST) -> dict[str, ast.AST]:
    """Return latest simple-name assignment by source order."""
    result: dict[str, ast.AST] = {}
    statements = sorted(
        (n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AnnAssign))),
        key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)),
    )
    for node in statements:
        value = node.value
        if value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                result[target.id] = value
    return result


def _resolve_operand(
    expr: ast.AST,
    assignments: dict[str, ast.AST],
    *,
    call_ids: set[int] | None = None,
    names: list[str] | None = None,
    seen_names: set[str] | None = None,
    depth: int = 0,
) -> tuple[list[ast.Call], list[str]]:
    """Follow variables and expression chains used as a boolean-op operand."""
    call_ids = set() if call_ids is None else call_ids
    names = [] if names is None else names
    seen_names = set() if seen_names is None else seen_names
    if depth > MAX_ALIAS_DEPTH:
        return [], names

    found: list[ast.Call] = []
    if isinstance(expr, ast.Name):
        if expr.id in assignments and expr.id not in seen_names:
            seen_names.add(expr.id)
            names.append(expr.id)
            nested, _ = _resolve_operand(
                assignments[expr.id], assignments, call_ids=call_ids, names=names,
                seen_names=seen_names, depth=depth + 1,
            )
            found.extend(nested)
        return found, names

    if isinstance(expr, ast.Call):
        if id(expr) not in call_ids:
            call_ids.add(id(expr))
            found.append(expr)
        if isinstance(expr.func, ast.Attribute):
            nested, _ = _resolve_operand(
                expr.func.value, assignments, call_ids=call_ids, names=names,
                seen_names=seen_names, depth=depth + 1,
            )
            found.extend(nested)
        for arg in expr.args:
            nested, _ = _resolve_operand(
                arg, assignments, call_ids=call_ids, names=names,
                seen_names=seen_names, depth=depth + 1,
            )
            found.extend(nested)
        for kw in expr.keywords:
            nested, _ = _resolve_operand(
                kw.value, assignments, call_ids=call_ids, names=names,
                seen_names=seen_names, depth=depth + 1,
            )
            found.extend(nested)
        return found, names

    if isinstance(expr, ast.Attribute):
        nested, _ = _resolve_operand(
            expr.value, assignments, call_ids=call_ids, names=names,
            seen_names=seen_names, depth=depth + 1,
        )
        found.extend(nested)
    elif isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
        for item in expr.elts:
            nested, _ = _resolve_operand(
                item, assignments, call_ids=call_ids, names=names,
                seen_names=seen_names, depth=depth + 1,
            )
            found.extend(nested)
    return found, names


def _find_center(profile: ast.Call) -> tuple[bool, list[float] | None]:
    if not isinstance(profile.func, ast.Attribute):
        return False, None
    current: ast.AST = profile.func.value
    while isinstance(current, ast.Call):
        if method_name(current) == "center":
            if len(current.args) == 2 and not current.keywords:
                values = [_literal_number(v) for v in current.args]
                return True, values if all(v is not None for v in values) else None
            return True, None
        if isinstance(current.func, ast.Attribute):
            current = current.func.value
        else:
            break
    return False, None


def _literal_number(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _literal_number(node.operand)
        if value is None:
            return None
        return -value if isinstance(node.op, ast.USub) else value
    return None


def _workplane_info(calls: list[ast.Call]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for call in calls:
        if method_name(call) != "Workplane" or not call.args:
            continue
        plane_node = call.args[0]
        if not isinstance(plane_node, ast.Constant) or not isinstance(plane_node.value, str):
            continue
        plane = plane_node.value.upper()
        if plane not in PLANE_NORMALS:
            continue
        origin: list[float] | None = None
        for keyword in call.keywords:
            if keyword.arg == "origin" and isinstance(keyword.value, (ast.Tuple, ast.List)):
                values = [_literal_number(v) for v in keyword.value.elts]
                if len(values) == 3 and all(v is not None for v in values):
                    origin = [float(v) for v in values]
        items.append({"plane": plane, "normal_axis": PLANE_NORMALS[plane], "origin": origin})
    return items


def _call_chain(calls: list[ast.Call]) -> list[str]:
    result: list[str] = []
    for call in sorted(calls, key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0))):
        name = method_name(call)
        if name and name not in result:
            result.append(name)
    return result


def inspect_cadquery_code(source: str) -> dict[str, Any]:
    """Analyze CadQuery syntax and variable provenance without executing it."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return {
            "parse_ok": False,
            "error": f"Синтаксическая ошибка в строке {exc.lineno}: {exc.msg}",
            "likely_agent_compatible": False,
        }

    assignments = _assignment_map(tree)
    all_calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    cuts = [node for node in all_calls if method_name(node) in CUT_METHODS]
    geometry_ops = sorted(
        {method_name(node) for node in all_calls if method_name(node) in GEOMETRY_METHODS}
    )
    all_planes = sorted({item["plane"] for item in _workplane_info(all_calls)})
    workplane_details = _workplane_info(all_calls)

    profiles: list[dict[str, Any]] = []
    seen_profiles: set[int] = set()
    alias_cut_args = 0
    direct_cut_args = 0
    all_cut_methods: list[str] = []

    for cut in cuts:
        cut_name = method_name(cut) or "cut"
        all_cut_methods.append(cut_name)
        # cut() receives a tool solid as an argument. cutBlind()/cutThruAll()
        # operate on the current Workplane receiver, where the sketch lives.
        if cut_name == "cut":
            operands = list(cut.args)
        elif isinstance(cut.func, ast.Attribute):
            operands = [cut.func.value]
        else:
            operands = []
        for operand_index, operand in enumerate(operands):
            if isinstance(operand, ast.Name):
                alias_cut_args += 1
            else:
                direct_cut_args += 1
            resolved, variable_chain = _resolve_operand(operand, assignments)
            resolved = sorted(resolved, key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)))
            operand_plane_infos = _workplane_info(resolved)
            plane_names = sorted({x["plane"] for x in operand_plane_infos})
            extrusion_values: list[float] = []
            for call in resolved:
                if method_name(call) == "extrude" and call.args:
                    value = _literal_number(call.args[0])
                    if value is not None:
                        extrusion_values.append(value)

            for call in resolved:
                kind = method_name(call)
                if kind not in PROFILE_METHODS or id(call) in seen_profiles:
                    continue
                seen_profiles.add(id(call))
                center_explicit, center_values = _find_center(call)
                # CadQuery profiles are centered on the active Workplane by default.
                center_mode = "explicit" if center_explicit else "workplane_origin_default"
                profile_args = [_literal_number(v) for v in call.args]
                profile_info = {
                    "type": kind,
                    "line": getattr(call, "lineno", None),
                    "cut_line": getattr(cut, "lineno", None),
                    "cut_operation": cut_name,
                    "operand_index": operand_index,
                    "supported_by_core": kind in CORE_PROFILE_METHODS,
                    "center_explicit": center_explicit,
                    "center_mode": center_mode,
                    "center_local": center_values if center_explicit else [0.0, 0.0],
                    "center_is_literal": center_values is not None if center_explicit else True,
                    "plane": plane_names,
                    "extrude_values": extrusion_values,
                    "variable_chain": variable_chain[:20],
                    "cut_operand_via_variable": isinstance(operand, ast.Name),
                    "nested_directly_in_cut": any(
                        isinstance(parent, ast.Call) and method_name(parent) in CUT_METHODS
                        for parent in _ancestors_for_node(tree, call)
                    ),
                    "literal_profile_args": profile_args,
                    "profile_args_are_literal": all(v is not None for v in profile_args),
                    "call_chain": _call_chain(resolved),
                }
                profiles.append(profile_info)

    unsupported_types = sorted({item["type"] for item in profiles if not item["supported_by_core"]})
    missing_centers = [p for p in profiles if p["center_mode"] == "workplane_origin_default"]
    unsupported_planes = sorted({plane for p in profiles for plane in p["plane"] if plane != "XY"})
    aliased_profiles = [p for p in profiles if p["cut_operand_via_variable"]]
    nonliteral_profiles = [p for p in profiles if not p["profile_args_are_literal"]]

    core_ready = bool(profiles) and not unsupported_types and not missing_centers and not unsupported_planes and not aliased_profiles and not nonliteral_profiles
    adaptable = bool(profiles) and not unsupported_types and not nonliteral_profiles and all(
        len(p["plane"]) == 1 and len(p["extrude_values"]) >= 1 for p in profiles
    )

    warnings: list[str] = []
    if unsupported_types:
        warnings.append("Неподдерживаемые ядром типы профилей: " + ", ".join(unsupported_types) + ".")
    if nonliteral_profiles:
        warnings.append("Есть размеры профилей, заданные выражениями или переменными; AST не вычисляет произвольные выражения.")
    if unsupported_planes:
        warnings.append("Профили используют плоскости вне XY; нужна проверенная трансформация координат.")
    if aliased_profiles:
        warnings.append("Профили прослежены через промежуточные переменные, но текущий оптимизатор может не параметризовать такую цепочку.")
    if missing_centers:
        warnings.append("Используется центр Workplane по умолчанию; текущему ядру требуется явный .center(x, y).")
    if not profiles:
        warnings.append("Не обнаружено профилей в аргументах cut(); возможно, модель построена через union/revolve/sweep или другую операцию.")
    recommendation = " ".join(warnings) if warnings else (
        "Структура похожа на контракт текущего оптимизатора. Далее обязательно проверить B-Rep, ограничения и результат оптимизации."
    )

    feature_counts: dict[str, int] = defaultdict(int)
    for node in all_calls:
        name = method_name(node)
        if name:
            feature_counts[name] += 1

    return {
        "parse_ok": True,
        "cut_operations": len(cuts),
        "cut_types": sorted(set(all_cut_methods)),
        "profile_count": len(profiles),
        "all_profile_feature_count": sum(1 for node in all_calls if method_name(node) in PROFILE_METHODS),
        "all_profile_feature_types": sorted({method_name(node) for node in all_calls if method_name(node) in PROFILE_METHODS}),
        "profiles": profiles,
        "profile_types": sorted({item["type"] for item in profiles}),
        "unsupported_profile_types": unsupported_types,
        "profiles_via_variables": alias_cut_args,
        "direct_cut_arguments": direct_cut_args,
        "workplanes": all_planes,
        "workplane_details": workplane_details,
        "possible_extrusion_axes": sorted({PLANE_NORMALS[p] for p in all_planes}),
        "profiles_missing_center": len(missing_centers),
        "profiles_on_unsupported_planes": len(unsupported_planes),
        "geometry_operations": geometry_ops,
        "feature_counts": dict(sorted(feature_counts.items())),
        "likely_agent_compatible": bool(core_ready),
        "potentially_adaptable": bool(adaptable),
        "recommendation": recommendation,
        "execution_note": "Статический AST-анализ: код не запускался, B-Rep и физические свойства не проверялись.",
    }


def _ancestors_for_node(root: ast.AST, target: ast.AST) -> list[ast.AST]:
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(root):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    result: list[ast.AST] = []
    current = target
    while current in parents:
        current = parents[current]
        result.append(current)
    return result
