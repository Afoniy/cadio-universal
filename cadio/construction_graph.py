from __future__ import annotations

"""Static CadQuery construction/dependency graph.

This module parses Python source only. It never executes user model code and
therefore produces a source-level construction graph, not a reconstructed
OpenCascade feature-history tree. Control-flow bodies and helper functions are
represented as static templates; their runtime expansion is intentionally not
invented.
"""

import ast
import hashlib
from collections import Counter, defaultdict
from typing import Any

MAX_SOURCE_CHARS = 200_000
MAX_GRAPH_NODES = 4_000
MAX_GRAPH_EDGES = 16_000

_PROFILE_METHODS = {
    "circle", "rect", "slot2D", "ellipse", "polygon", "polyline", "spline", "close",
    "moveTo", "lineTo", "threePointArc", "radiusArc", "tangentArcPoint",
    "hLine", "vLine", "polarLine", "sagittaArc", "ellipseArc", "bezier",
    "splineApprox", "parametricCurve", "line", "hLineTo", "vLineTo",
    "polarLineTo", "hole", "cboreHole", "cskHole",
}
_CUT_METHODS = {"cut", "cutBlind", "cutThruAll"}
_BOOLEAN_METHODS = _CUT_METHODS | {"union", "intersect", "combine", "fuse", "common"}
_SOLID_FEATURE_METHODS = {
    "box", "sphere", "cylinder", "cone", "wedge", "extrude", "revolve",
    "loft", "sweep", "shell", "thicken", "prism", "makeSolid",
}
_MODIFY_METHODS = {"fillet", "chamfer", "shell", "clean", "removeSplitter"}
_TRANSFORM_METHODS = {
    "translate", "rotate", "rotateAboutCenter", "mirror", "scale",
    "transformShape", "transformGeometry", "move", "moved", "located",
}
_SELECTOR_METHODS = {
    "faces", "edges", "vertices", "wires", "solids", "shells", "compounds",
    "workplane", "workplaneFromTagged", "pushPoints", "center", "centerOfMass",
    "section", "add", "tag", "end", "each", "eachpoint", "vals", "val", "all", "first", "last",
    "item", "objects", "newObject", "toPending",
}
_CONSTRUCTOR_METHODS = {"Workplane", "Sketch", "Plane", "Vector", "Location"}


def _unparse(node: ast.AST | None, source: str, limit: int = 260) -> str:
    if node is None:
        return ""
    try:
        value = ast.get_source_segment(source, node) or ast.unparse(node)
    except Exception:
        try:
            value = ast.unparse(node)
        except Exception:
            value = type(node).__name__
    value = " ".join(str(value).split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _target_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        out: list[str] = []
        for item in node.elts:
            out.extend(_target_names(item))
        return out
    return []


def _method_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return _unparse(call.func, "", 100)


def _call_path(call: ast.Call, source: str) -> str:
    try:
        return ast.unparse(call.func)
    except Exception:
        return _unparse(call.func, source, 120)


def _category(method: str, path: str, receiver_is_cad: bool) -> tuple[str, str, bool]:
    if method in _CONSTRUCTOR_METHODS or path.endswith(".Workplane"):
        return "constructor", "Создание рабочей плоскости / CAD-объекта", True
    if method in _PROFILE_METHODS:
        return "profile", "Построение 2D-профиля", True
    if method in _BOOLEAN_METHODS:
        return "boolean", "Булева операция / вырез", True
    if method in _SOLID_FEATURE_METHODS:
        return "solid_feature", "Создание или формирование 3D-геометрии", True
    if method in _MODIFY_METHODS:
        return "modify", "Изменение геометрии", True
    if method in _TRANSFORM_METHODS:
        return "transform", "Преобразование геометрии", True
    if method in _SELECTOR_METHODS:
        return "selection", "Выбор / переход по Workplane", True
    if receiver_is_cad:
        return "cadquery_other", "Другая операция CadQuery (не классифицирована)", True
    if path.startswith("cq.") or ".Workplane" in path or path.startswith("cadquery."):
        return "cadquery_other", "Вызов CadQuery", True
    return "python_call", "Вызов Python-функции / внешней библиотеки", False


class _GraphBuilder:
    def __init__(self, source: str):
        self.source = source
        self.lines = source.splitlines()
        self.nodes: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []
        self.node_by_id: dict[str, dict[str, Any]] = {}
        self._next_node = 0
        self._edge_keys: set[tuple[str, str, str]] = set()
        self.function_defs: dict[str, str] = {}
        self.function_returns: dict[str, list[str]] = defaultdict(list)
        self.control_counts: Counter[str] = Counter()
        self.call_counts: Counter[str] = Counter()
        self.opaque_calls: list[str] = []
        self.warnings: list[str] = []
        self.result_variables: list[str] = []
        self.represented_call_ids: set[int] = set()
        self.ast_call_count = 0
        self.root_id = self.add_node(
            parent_id=None, kind="module", category="root", operation="module",
            label="Исходный CadQuery Python-код", line=1,
            end_line=max(1, len(self.lines)), snippet="",
        )

    def add_node(self, *, parent_id: str | None, kind: str, category: str,
                 operation: str, label: str, line: int, end_line: int | None = None,
                 snippet: str = "", **extra: Any) -> str:
        if len(self.nodes) >= MAX_GRAPH_NODES:
            raise ValueError(f"Граф слишком велик: превышен лимит {MAX_GRAPH_NODES} узлов.")
        node_id = f"n{self._next_node:05d}"
        self._next_node += 1
        node = {
            "id": node_id, "parent_id": parent_id, "kind": kind,
            "category": category, "operation": operation, "label": label,
            "line": max(1, int(line or 1)),
            "end_line": max(1, int(end_line or line or 1)),
            "snippet": snippet,
        }
        node.update(extra)
        self.nodes.append(node)
        self.node_by_id[node_id] = node
        return node_id

    def add_edge(self, source_id: str | None, target_id: str | None,
                 kind: str, label: str = "") -> None:
        if not source_id or not target_id or source_id == target_id:
            return
        key = (source_id, target_id, kind)
        if key in self._edge_keys:
            return
        if len(self.edges) >= MAX_GRAPH_EDGES:
            raise ValueError(f"Граф слишком велик: превышен лимит {MAX_GRAPH_EDGES} связей.")
        if source_id not in self.node_by_id or target_id not in self.node_by_id:
            return
        self._edge_keys.add(key)
        self.edges.append({"source": source_id, "target": target_id, "kind": kind, "label": label})

    def _add_name_dependencies(self, expr: ast.AST | None, consumer_id: str,
                               symbols: dict[str, str], *, skip: set[str] | None = None) -> None:
        if expr is None:
            return
        skip = skip or set()
        for item in ast.walk(expr):
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load):
                if item.id in skip:
                    continue
                source_id = symbols.get(item.id)
                if source_id:
                    self.add_edge(source_id, consumer_id, "data", item.id)

    def _process_expr(self, expr: ast.AST | None, parent_id: str,
                      symbols: dict[str, str], *, receiver_context: bool = False) -> str | None:
        if expr is None:
            return None
        if isinstance(expr, ast.Name):
            return symbols.get(expr.id)
        if isinstance(expr, ast.Call):
            self.represented_call_ids.add(id(expr))
            method = _method_name(expr)
            path = _call_path(expr, self.source)
            receiver_expr = expr.func.value if isinstance(expr.func, ast.Attribute) else None
            receiver_id = self._process_expr(receiver_expr, parent_id, symbols) if receiver_expr else None
            receiver_is_cad = bool(receiver_id and self.node_by_id.get(receiver_id, {}).get("is_cadquery"))
            helper_returns_cad = False
            helper_function_id = None
            if isinstance(expr.func, ast.Name):
                helper_function_id = self.function_defs.get(expr.func.id)
                helper_returns_cad = any(self.node_by_id.get(ret_id, {}).get("is_cadquery")
                                         for ret_id in self.function_returns.get(expr.func.id, []))
            category, description, is_cad = _category(method, path, receiver_is_cad)
            if helper_returns_cad:
                category, description, is_cad = "helper_call", "Вызов пользовательской функции, возвращающей CadQuery-объект", True
            args = [_unparse(x, self.source, 180) for x in expr.args]
            keywords = [f"{x.arg}={_unparse(x.value, self.source, 160)}" for x in expr.keywords]
            line = getattr(expr, "lineno", 1)
            node_id = self.add_node(
                parent_id=parent_id, kind="operation", category=category,
                operation=method, label=f"{method}()" if method else path,
                line=line, end_line=getattr(expr, "end_lineno", line),
                column=getattr(expr, "col_offset", -1),
                end_column=getattr(expr, "end_col_offset", -1),
                snippet=_unparse(expr, self.source, 280), call_path=path,
                arguments=args, keywords=keywords, description=description,
                is_cadquery=is_cad, recognized_cut_feature=False,
                output_variables=[],
            )
            self.call_counts[category] += 1
            if receiver_id:
                self.add_edge(receiver_id, node_id, "chain", "получатель операции")
            if isinstance(expr.func, ast.Name):
                function_id = helper_function_id or self.function_defs.get(expr.func.id)
                if function_id:
                    self.add_edge(function_id, node_id, "function_call", "вызов функции")
                    for ret_id in self.function_returns.get(expr.func.id, []):
                        self.add_edge(ret_id, node_id, "function_return", "возможный результат функции")
            # Nested CAD expressions in arguments become child operations; simple
            # variable arguments become explicit data-dependency edges.
            for arg in expr.args:
                arg_id = self._process_expr(arg, node_id, symbols)
                if arg_id:
                    self.add_edge(arg_id, node_id, "input", "аргумент операции")
                else:
                    self._add_name_dependencies(arg, node_id, symbols)
            for kw in expr.keywords:
                arg_id = self._process_expr(kw.value, node_id, symbols)
                if arg_id:
                    self.add_edge(arg_id, node_id, "input", kw.arg or "keyword")
                else:
                    self._add_name_dependencies(kw.value, node_id, symbols)
            # For a method receiver which is a simple variable, _process_expr
            # already returned the producer; for complex receiver expressions,
            # dependencies are represented by the receiver chain edge above.
            if not is_cad and method not in {"range", "enumerate", "zip", "len", "min", "max", "sum", "float", "int", "str", "bool", "list", "tuple", "dict", "set", "print"}:
                self.opaque_calls.append(f"{path} (строка {line})")
            return node_id
        if isinstance(expr, ast.Attribute):
            return self._process_expr(expr.value, parent_id, symbols)
        if isinstance(expr, ast.Lambda):
            return None
        # Non-call expressions do not become separate graph nodes. Their nested
        # calls are preserved and their names are connected by the enclosing
        # assignment/control node.
        last: str | None = None
        for child in ast.iter_child_nodes(expr):
            if isinstance(child, ast.expr):
                child_id = self._process_expr(child, parent_id, symbols)
                if child_id:
                    last = child_id
        return last

    def _statement_node(self, stmt: ast.stmt, parent_id: str, kind: str,
                         label: str, category: str = "source") -> str:
        return self.add_node(
            parent_id=parent_id, kind=kind, category=category,
            operation=type(stmt).__name__, label=label,
            line=getattr(stmt, "lineno", 1),
            end_line=getattr(stmt, "end_lineno", getattr(stmt, "lineno", 1)),
            snippet=_unparse(stmt, self.source, 360),
        )

    def _assign(self, stmt: ast.Assign | ast.AnnAssign | ast.NamedExpr,
                parent_id: str, symbols: dict[str, str]) -> None:
        value = stmt.value
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        names = [name for target in targets for name in _target_names(target)]
        label = ", ".join(names) if names else "присваивание"
        assign_id = self._statement_node(stmt, parent_id, "assignment", label, "variable")
        value_id = self._process_expr(value, assign_id, symbols)
        if value_id:
            self.add_edge(value_id, assign_id, "produces", "значение присваивается")
        elif value is not None:
            parameter_id = self.add_node(
                parent_id=assign_id, kind="parameter", category="parameter",
                operation="value", label=_unparse(value, self.source, 120),
                line=getattr(value, "lineno", getattr(stmt, "lineno", 1)),
                end_line=getattr(value, "end_lineno", getattr(stmt, "lineno", 1)),
                snippet=_unparse(value, self.source, 200),
                value=(value.value if isinstance(value, ast.Constant) and isinstance(value.value, (str, int, float, bool, type(None))) else None),
            )
            self.add_edge(parameter_id, assign_id, "produces", "значение переменной")
            self._add_name_dependencies(value, assign_id, symbols)
        for target in targets:
            for name in _target_names(target):
                var_id = self.add_node(
                    parent_id=assign_id, kind="variable", category="variable",
                    operation="bind", label=name, line=getattr(stmt, "lineno", 1),
                    end_line=getattr(stmt, "end_lineno", getattr(stmt, "lineno", 1)),
                    snippet=f"{name} = {_unparse(value, self.source, 180)}",
                    variable=name,
                    is_cadquery=bool(value_id and self.node_by_id.get(value_id, {}).get("is_cadquery")),
                )
                self.add_edge(assign_id, var_id, "binds", name)
                if value_id:
                    self.node_by_id[value_id]["output_variables"].append(name) if "output_variables" in self.node_by_id[value_id] else None
                symbols[name] = var_id
                if name in {"result", "part", "model", "final_shape", "solid"}:
                    self.result_variables.append(name)

    def _merge_symbols(self, control_id: str, before: dict[str, str],
                       branches: list[dict[str, str]], symbols: dict[str, str],
                       line: int) -> None:
        names = set(before)
        for branch in branches:
            names.update(branch)
        for name in sorted(names):
            candidates = []
            for branch in branches:
                candidate = branch.get(name, before.get(name))
                if candidate and candidate not in candidates:
                    candidates.append(candidate)
            if len(candidates) > 1:
                merge_id = self.add_node(
                    parent_id=control_id, kind="merge", category="control",
                    operation="phi", label=f"{name}: слияние ветвей", line=line,
                    snippet="Статическое объединение возможных значений; runtime-путь неизвестен.",
                    variable=name,
                )
                for candidate in candidates:
                    self.add_edge(candidate, merge_id, "merge", "возможное значение")
                symbols[name] = merge_id
            elif candidates:
                symbols[name] = candidates[0]

    def _process_block(self, statements: list[ast.stmt], parent_id: str,
                       symbols: dict[str, str]) -> None:
        for stmt in statements:
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                self._assign(stmt, parent_id, symbols)
            elif isinstance(stmt, ast.Expr):
                stmt_id = self._statement_node(stmt, parent_id, "statement", "Вычисление выражения")
                self._process_expr(stmt.value, stmt_id, symbols)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_id = self._statement_node(stmt, parent_id, "function", f"def {stmt.name}()", "function")
                self.function_defs[stmt.name] = fn_id
                local = dict(symbols)
                for decorator in stmt.decorator_list:
                    self._process_expr(decorator, fn_id, symbols)
                for default in list(stmt.args.defaults) + [x for x in stmt.args.kw_defaults if x is not None]:
                    self._process_expr(default, fn_id, symbols)
                if stmt.returns is not None:
                    self._process_expr(stmt.returns, fn_id, symbols)
                all_args = list(stmt.args.posonlyargs) + list(stmt.args.args) + list(stmt.args.kwonlyargs)
                if stmt.args.vararg is not None:
                    all_args.append(stmt.args.vararg)
                if stmt.args.kwarg is not None:
                    all_args.append(stmt.args.kwarg)
                for arg in all_args:
                    if arg.annotation is not None:
                        self._process_expr(arg.annotation, fn_id, symbols)
                for arg in all_args:
                    param_id = self.add_node(
                        parent_id=fn_id, kind="parameter", category="parameter",
                        operation="function_parameter", label=arg.arg,
                        line=arg.lineno if hasattr(arg, "lineno") else stmt.lineno,
                        snippet=f"Параметр функции {stmt.name}", variable=arg.arg,
                    )
                    local[arg.arg] = param_id
                self.control_counts["functions"] += 1
                self._process_block(stmt.body, fn_id, local)
                continue
            elif isinstance(stmt, ast.Return):
                ret_id = self._statement_node(stmt, parent_id, "return", "Возврат значения", "function")
                value_id = self._process_expr(stmt.value, ret_id, symbols)
                if value_id:
                    self.add_edge(value_id, ret_id, "returns", "значение return")
                    self.node_by_id[ret_id]["is_cadquery"] = bool(self.node_by_id.get(value_id, {}).get("is_cadquery"))
                # Attach return to the nearest enclosing function node.
                cursor = parent_id
                while cursor and self.node_by_id[cursor].get("kind") != "function":
                    cursor = self.node_by_id[cursor].get("parent_id")
                if cursor:
                    fn_name = self.node_by_id[cursor]["label"][4:-2]
                    self.function_returns[fn_name].append(ret_id)
            elif isinstance(stmt, ast.If):
                control_id = self._statement_node(stmt, parent_id, "control", "Условие if", "control")
                self._process_expr(stmt.test, control_id, symbols)
                self._add_name_dependencies(stmt.test, control_id, symbols)
                before = dict(symbols)
                left, right = dict(before), dict(before)
                self.control_counts["branches"] += 1
                self._process_block(stmt.body, control_id, left)
                if stmt.orelse:
                    else_id = self.add_node(parent_id=control_id, kind="branch", category="control",
                                            operation="else", label="Иначе", line=stmt.orelse[0].lineno,
                                            snippet="Ветка else")
                    self._process_block(stmt.orelse, else_id, right)
                else:
                    right = before
                self._merge_symbols(control_id, before, [left, right], symbols, stmt.lineno)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                loop_id = self._statement_node(stmt, parent_id, "control", "Цикл for" if isinstance(stmt, (ast.For, ast.AsyncFor)) else "Цикл while", "control")
                before = dict(symbols)
                body_symbols = dict(before)
                if isinstance(stmt, (ast.For, ast.AsyncFor)):
                    self._process_expr(stmt.iter, loop_id, symbols)
                    self._add_name_dependencies(stmt.iter, loop_id, symbols)
                    for name in _target_names(stmt.target):
                        loop_var = self.add_node(parent_id=loop_id, kind="parameter", category="parameter",
                                                 operation="loop_variable", label=name, line=stmt.lineno,
                                                 snippet="Переменная цикла; фактические значения не вычисляются.", variable=name)
                        body_symbols[name] = loop_var
                else:
                    self._process_expr(stmt.test, loop_id, symbols)
                    self._add_name_dependencies(stmt.test, loop_id, symbols)
                self.control_counts["loops"] += 1
                self.node_by_id[loop_id]["runtime_expansion"] = "template"
                self._process_block(stmt.body, loop_id, body_symbols)
                if stmt.orelse:
                    else_id = self.add_node(parent_id=loop_id, kind="branch", category="control",
                                            operation="loop_else", label="Иначе / цикл завершён", line=stmt.orelse[0].lineno,
                                            snippet="Ветка завершения цикла")
                    self._process_block(stmt.orelse, else_id, body_symbols)
                self._merge_symbols(loop_id, before, [before, body_symbols], symbols, stmt.lineno)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                control_id = self._statement_node(stmt, parent_id, "control", "Контекст with", "control")
                for item in stmt.items:
                    self._process_expr(item.context_expr, control_id, symbols)
                    if item.optional_vars:
                        for name in _target_names(item.optional_vars):
                            symbols[name] = control_id
                self._process_block(stmt.body, control_id, dict(symbols))
            elif isinstance(stmt, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                control_id = self._statement_node(stmt, parent_id, "control", "Блок try / except", "control")
                branches = []
                for handler in stmt.handlers:
                    if handler.type is not None:
                        self._process_expr(handler.type, control_id, symbols)
                for label, block in [("try", stmt.body), ("except", [s for h in stmt.handlers for s in h.body]), ("else", stmt.orelse), ("finally", stmt.finalbody)]:
                    if not block:
                        continue
                    branch_id = self.add_node(parent_id=control_id, kind="branch", category="control",
                                              operation=label, label=label, line=block[0].lineno,
                                              snippet=f"Ветка {label}")
                    branch_symbols = dict(symbols)
                    self._process_block(block, branch_id, branch_symbols)
                    branches.append(branch_symbols)
                if branches:
                    self._merge_symbols(control_id, dict(symbols), branches, symbols, stmt.lineno)
            elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                label = ast.unparse(stmt)
                self._statement_node(stmt, parent_id, "import", label, "source")
            elif isinstance(stmt, (ast.Pass, ast.Break, ast.Continue, ast.Global, ast.Nonlocal)):
                self._statement_node(stmt, parent_id, "statement", type(stmt).__name__, "source")
            elif isinstance(stmt, ast.ClassDef):
                class_id = self._statement_node(stmt, parent_id, "class", f"class {stmt.name}", "function")
                for base in stmt.bases:
                    self._process_expr(base, class_id, symbols)
                for keyword in stmt.keywords:
                    self._process_expr(keyword.value, class_id, symbols)
                for decorator in stmt.decorator_list:
                    self._process_expr(decorator, class_id, symbols)
                self._process_block(stmt.body, class_id, dict(symbols))
            elif isinstance(stmt, ast.Match):
                control_id = self._statement_node(stmt, parent_id, "control", "Ветвление match", "control")
                self._process_expr(stmt.subject, control_id, symbols)
                branches = []
                before = dict(symbols)
                self.control_counts["branches"] += 1
                for case in stmt.cases:
                    branch_id = self.add_node(parent_id=control_id, kind="branch", category="control",
                                              operation="case", label="Ветка case", line=case.body[0].lineno if case.body else stmt.lineno,
                                              snippet="Шаблон сопоставления; runtime-выбор неизвестен.")
                    for pattern_part in ast.walk(case.pattern):
                        if isinstance(pattern_part, ast.expr):
                            self._process_expr(pattern_part, branch_id, symbols)
                    if case.guard is not None:
                        self._process_expr(case.guard, branch_id, symbols)
                    branch_symbols = dict(before)
                    self._process_block(case.body, branch_id, branch_symbols)
                    branches.append(branch_symbols)
                if branches:
                    self._merge_symbols(control_id, before, branches, symbols, stmt.lineno)
            else:
                opaque_id = self._statement_node(stmt, parent_id, "opaque_statement", type(stmt).__name__, "opaque")
                self.warnings.append(f"Конструкция {type(stmt).__name__} в строке {stmt.lineno} показана как непрозрачный оператор.")
                for child in ast.iter_child_nodes(stmt):
                    if isinstance(child, ast.expr):
                        self._process_expr(child, opaque_id, symbols)

    def build(self, tree: ast.Module) -> dict[str, Any]:
        self.ast_call_count = sum(1 for item in ast.walk(tree) if isinstance(item, ast.Call))
        self._process_block(tree.body, self.root_id, {})
        self._annotate_cut_features()
        self._connect_data_lineage()
        self._build_tree()
        categories = Counter(node["category"] for node in self.nodes)
        operation_nodes = [node for node in self.nodes if node["kind"] == "operation"]
        cad_nodes = [node for node in operation_nodes if node.get("is_cadquery")]
        cut_nodes = [node for node in operation_nodes if node.get("operation") in _CUT_METHODS]
        loop_count = self.control_counts["loops"]
        unrepresented_calls = max(0, self.ast_call_count - len(self.represented_call_ids))
        if unrepresented_calls:
            self.warnings.append(f"{unrepresented_calls} вызов(а) AST находятся в аннотациях/декораторах или неподдерживаемом синтаксическом контексте и не разложены на отдельные узлы.")
        if loop_count:
            self.warnings.append("Тела циклов показаны как шаблоны операций; фактическое число повторений без выполнения Python-кода неизвестно.")
        if self.control_counts["branches"]:
            self.warnings.append("Ветви if/else показаны все; какой путь выполняется при конкретных параметрах, статически не определяется.")
        if self.control_counts["functions"]:
            self.warnings.append("Функции показаны как определения и точки вызова; динамические побочные эффекты и рекурсия не раскрываются.")
        if self.opaque_calls:
            self.warnings.append("Есть вызовы Python / внешних библиотек, влияние которых на CAD-геометрию не подтверждено.")
        return {
            "schema_version": "1.0",
            "graph_kind": "static_source_construction_and_dependency_graph",
            "execution_performed": False,
            "source": {
                "sha256": hashlib.sha256(self.source.encode("utf-8")).hexdigest(),
                "characters": len(self.source),
                "lines": len(self.lines),
            },
            "summary": {
                "node_count": len(self.nodes),
                "edge_count": len(self.edges),
                "operation_count": len(operation_nodes),
                "cadquery_operation_count": len(cad_nodes),
                "opaque_call_count": len(self.opaque_calls),
                "ast_call_count": self.ast_call_count,
                "represented_call_count": len(self.represented_call_ids),
                "unrepresented_call_count": unrepresented_calls,
                "cut_operation_count": len(cut_nodes),
                "recognized_cut_feature_count": sum(1 for n in cut_nodes if n.get("recognized_cut_feature")),
                "profile_operation_count": sum(1 for n in operation_nodes if n["category"] == "profile"),
                "function_count": self.control_counts["functions"],
                "branch_count": self.control_counts["branches"],
                "loop_count": loop_count,
                "result_variables": sorted(set(self.result_variables)),
                "categories": dict(categories),
            },
            "coverage": {
                "parser": "Python AST",
                "source_is_executed": False,
                "all_ast_calls_are_represented": unrepresented_calls == 0,
                "ast_call_count": self.ast_call_count,
                "represented_call_count": len(self.represented_call_ids),
                "runtime_instances_expanded": False,
                "brep_feature_history_reconstructed": False,
                "recognized_cut_profiles_are_static_candidates": True,
            },
            "nodes": self.nodes,
            "edges": self.edges,
            "tree": self.tree,
            "recognized_cut_features": self.cut_features,
            "opaque_calls": self.opaque_calls[:200],
            "warnings": list(dict.fromkeys(self.warnings)),
        }

    def _annotate_cut_features(self) -> None:
        self.cut_features: list[dict[str, Any]] = []
        try:
            # Reuse CADio's AST-only recognizer; no model code is executed.
            from .universal import extract_cut_features
            features = extract_cut_features(self.source)
        except Exception as exc:
            self.warnings.append(f"Классификатор cut-профилей недоступен: {type(exc).__name__}: {exc}")
            return

        index: dict[tuple[int, int, str], list[dict[str, Any]]] = defaultdict(list)
        for node in self.nodes:
            if node.get("kind") == "operation":
                key = (int(node.get("line", 0)), int(node.get("column", -1)), str(node.get("operation", "")))
                index[key].append(node)

        for feature in features:
            record = feature.public()
            self.cut_features.append(record)
            cut_key = (int(record.get("line", 0)), int(record.get("column", -1)), str(record.get("operation", "")))
            matched_cut_nodes = index.get(cut_key, [])
            if not matched_cut_nodes:
                self.warnings.append(
                    f"Не удалось точно сопоставить {record.get('operation')} в строке {record.get('line')} с узлом AST."
                )
            for cut in matched_cut_nodes:
                cut["recognized_cut_feature"] = True
                cut["cut_feature"] = record

            for profile in record.get("profiles", []):
                profile_key = (
                    int(profile.get("line", 0)),
                    int(profile.get("column", -1)),
                    str(profile.get("type", "")),
                )
                for profile_node in index.get(profile_key, []):
                    profile_node["recognized_profile"] = True
                    profile_node["profile_id"] = profile.get("profile_id")
                    for cut_node in matched_cut_nodes:
                        self.add_edge(profile_node["id"], cut_node["id"], "cut_profile", "распознанный профиль этого выреза")
    def _connect_data_lineage(self) -> None:
        # Every dependency edge remains explicit. Add a reverse "feeds" edge is
        # intentionally omitted to keep the graph a directed acyclic data flow.
        pass

    def _build_tree(self) -> None:
        children: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
        for node in self.nodes:
            children[node.get("parent_id")].append(node)

        def make(node: dict[str, Any], depth: int = 0) -> dict[str, Any]:
            if depth > 100:
                return {**node, "children": [], "truncated": True}
            return {**node, "children": [make(child, depth + 1) for child in children.get(node["id"], [])]}

        self.tree = make(self.node_by_id[self.root_id])


def build_construction_graph(source: str) -> dict[str, Any]:
    """Build a bounded static construction/dependency graph from CadQuery code."""
    if not isinstance(source, str) or not source.strip():
        raise ValueError("Пустой CadQuery-код: нечего анализировать.")
    if source.startswith("\ufeff"):
        source = source.lstrip("\ufeff")
    if len(source) > MAX_SOURCE_CHARS:
        raise ValueError(f"Код превышает ограничение {MAX_SOURCE_CHARS} символов.")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ValueError(f"Синтаксическая ошибка Python в строке {exc.lineno}: {exc.msg}") from exc
    builder = _GraphBuilder(source)
    return builder.build(tree)
