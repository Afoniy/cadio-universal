$ErrorActionPreference = 'Stop'
$Project = 'D:\cadquery_agent'
if (-not (Test-Path (Join-Path $Project 'cadio\universal.py'))) {
    throw "Не найден CADio-проект в $Project. Положи этот скрипт рядом с папкой проекта или измени переменную Project в начале файла."
}
Set-Location $Project
$Python = Join-Path $Project 'venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = (Get-Command python -ErrorAction Stop).Source }
$PatchFile = Join-Path $Project 'apply_cadio_review_fixes.py'
$PythonPatch = @'
from __future__ import annotations
import os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path.cwd()
BACKUP = ROOT / "backups" / ("review_fixes_" + time.strftime("%Y%m%d_%H%M%S"))
FILES = [
    "cadio/universal.py",
    "cadio/construction_graph.py",
    "cadio/baseline.py",
    "cadio/beam.py",
    "cadio/cli.py",
    "cadio/math_core/feature_registry.py",
    "cadio/math_core/test_math_core.py",
    "cadio_universal_test_suite.py",
    "webapp/static/universal.html",
    "webapp/static/cadio.html",
    "webapp/static/index.html",
    "README_CADIO_UNIVERSAL_RU.md",
]

class PatchError(RuntimeError):
    pass


def load_text(path: Path):
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    newline = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    return text, bom, newline


def apply_once(text: str, old: str, new: str, label: str):
    count = text.count(old)
    if count != 1:
        raise PatchError(f"{label}: ожидался ровно 1 участок, найдено {count}. Файлы не изменены.")
    return text.replace(old, new, 1)


def apply_block(text: str, start_marker: str, end_marker: str, replacement: str, label: str):
    if text.count(start_marker) != 1 or text.count(end_marker) != 1:
        raise PatchError(f"{label}: маркеры не уникальны или не найдены. Файлы не изменены.")
    start = text.index(start_marker)
    end = text.index(end_marker, start)
    if end <= start:
        raise PatchError(f"{label}: нарушен порядок маркеров. Файлы не изменены.")
    return text[:start] + replacement.rstrip() + text[end:]


# Read and validate every target before writing anything. Local changes that do
# not match the reviewed GitHub source cause a safe stop instead of blind edits.
original = {}
meta = {}
for rel in FILES:
    path = ROOT / rel
    if not path.is_file():
        raise PatchError(f"Не найден обязательный файл: {rel}. Ничего не изменено.")
    original[rel], bom, nl = load_text(path)
    meta[rel] = (bom, nl)
updated = dict(original)

# 1) Scope-aware AST assignment lookup. Nested functions/classes must not
# overwrite same-named variables in the enclosing module/function.
p = "cadio/universal.py"
new_assignments = '''def _assignments(tree: ast.AST, *, before: ast.AST | None = None) -> dict[str, ast.AST]:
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
'''
updated[p] = apply_block(updated[p], "def _assignments(", "\n\ndef _resolve_calls(", new_assignments, "universal.py lexical scopes")

# Give every cut/profile AST call a column coordinate, so two operations on the
# same source line cannot be cross-linked in the construction graph.
updated[p] = apply_once(
    updated[p],
    "    line: int\n    variable_chain: list[str]",
    "    line: int\n    column: int\n    variable_chain: list[str]",
    "CutFeature column field",
)
updated[p] = apply_once(
    updated[p],
    '            "line": self.line,\n            "variable_chain": list(self.variable_chain),',
    '            "line": self.line,\n            "column": self.column,\n            "variable_chain": list(self.variable_chain),',
    "CutFeature public column",
)
updated[p] = apply_once(
    updated[p],
    '{"profile_id": self.profile_ids.get(id(call)), "type": _method(call), "line": call.lineno}',
    '{"profile_id": self.profile_ids.get(id(call)), "type": _method(call), "line": call.lineno, "column": call.col_offset}',
    "profile public column",
)
updated[p] = apply_once(
    updated[p],
    'expression_span=_span(source, operand), line=node.lineno,\n                variable_chain=names[:30], parameter_kind=kind,',
    'expression_span=_span(source, operand), line=node.lineno, column=node.col_offset,\n                variable_chain=names[:30], parameter_kind=kind,',
    "sketch cut column",
)
updated[p] = apply_once(
    updated[p],
    'expression_span=_span(source, node), line=node.lineno,\n            variable_chain=names[:30], parameter_kind="direct_hole",',
    'expression_span=_span(source, node), line=node.lineno, column=node.col_offset,\n            variable_chain=names[:30], parameter_kind="direct_hole",',
    "direct hole column",
)

# 2) Projected Adam: one-sided finite differences must be based at the current
# iterate, not the best point ever seen (which may be elsewhere).
p = "cadio/baseline.py"
updated[p] = apply_once(updated[p],
    '    best_value = float(fun(to_physical(u))); nfev += 1\n    no_improve = 0',
    '    best_value = float(fun(to_physical(u))); nfev += 1\n    current_value = best_value\n    no_improve = 0',
    "ProjectedAdam current objective")
updated[p] = apply_once(updated[p], '(fp - best_value) / (up[j] - u[j])', '(fp - current_value) / (up[j] - u[j])', "ProjectedAdam forward difference")
updated[p] = apply_once(updated[p], '(best_value - fm) / (u[j] - um[j])', '(current_value - fm) / (u[j] - um[j])', "ProjectedAdam backward difference")
updated[p] = apply_once(updated[p],
    '        value = float(fun(x)); nfev += 1\n        if np.isfinite(value)',
    '        value = float(fun(x)); nfev += 1\n        current_value = value\n        if np.isfinite(value)',
    "ProjectedAdam update current objective")

# 3) Classic beam engine: reports and objective scaling must use the chosen
# axis (Ix OR Iy), not always Ix when bending_axis='Y'.
p = "cadio/beam.py"
updated[p] = apply_once(updated[p],
    '    """Measure Ix from the actual B-Rep section with OpenCascade properties."""',
    '    """Measure the selected centroidal area moment from the actual B-Rep section."""',
    "beam inertia docstring")
updated[p] = apply_once(updated[p],
    '    initial_props = exact_section_properties(case, w0, y0)\n    initial_ix = float(initial_props["Ix_mm4"])\n    initial_volume_expected = float(initial_props["material_volume_mm3"])',
    '    initial_props = exact_section_properties(case, w0, y0)\n    initial_objective = exact_value(w0, y0)\n    initial_volume_expected = float(initial_props["material_volume_mm3"])',
    "beam selected-axis initial objective")
updated[p] = updated[p].replace("initial_ix", "initial_objective")
updated[p] = updated[p].replace("cad_ix_initial", "cad_objective_initial")
updated[p] = updated[p].replace("final_ix_exact", "final_objective_exact")
updated[p] = updated[p].replace("final_ix_cad", "final_objective_cad")
updated[p] = apply_once(updated[p],
    '"objective_Ix_mm4": value, "minimum_clearance_mm":',
    '"objective_axis": bending_axis, "objective_inertia_mm4": value, "minimum_clearance_mm":',
    "beam history axis label")

# 4) FeatureRegistry stores profile IDs (mapping values), not AST object keys.
p = "cadio/math_core/feature_registry.py"
updated[p] = apply_once(updated[p],
    '        if isinstance(profile_ids, Mapping):\n            profile_ids = tuple(profile_ids.keys())',
    '        if isinstance(profile_ids, Mapping):\n            profile_ids = tuple(profile_ids.values())',
    "feature registry profile ID values")

# 5) CLI expose parameters already supported by the universal engine.
p = "cadio/cli.py"
updated[p] = apply_once(updated[p],
    '        objective_stations=args.stations, seed=args.seed, restarts=args.restarts,\n        require_single_solid=not args.allow_multiple_solids,',
    '        objective_stations=args.stations, clearance_stations=args.clearance_stations,\n        optimize_sizes=args.optimize_sizes, max_size_scale=args.max_size_scale,\n        max_volume_change_percent=args.max_volume_change_percent,\n        seed=args.seed, restarts=args.restarts,\n        require_single_solid=not args.allow_multiple_solids,',
    "CLI universal optimizer arguments")
updated[p] = apply_once(updated[p],
    '    p.add_argument("--stations", type=int, default=5)\n    p.add_argument("--seed", type=int, default=42)',
    '    p.add_argument("--stations", type=int, default=5)\n    p.add_argument("--clearance-stations", type=int, default=21)\n    p.add_argument("--optimize-sizes", action="store_true", help="Разрешить общий масштаб размера каждого распознанного профиля")\n    p.add_argument("--max-size-scale", type=float, default=1.5)\n    p.add_argument("--max-volume-change-percent", type=float, default=5.0)\n    p.add_argument("--seed", type=int, default=42)',
    "CLI universal size and clearance options")

# 6) Construction graph: use exact AST coordinates instead of line-only keys.
p = "cadio/construction_graph.py"
updated[p] = apply_once(updated[p],
    '                line=line, end_line=getattr(expr, "end_lineno", line),\n                snippet=_unparse(expr, self.source, 280), call_path=path,',
    '                line=line, end_line=getattr(expr, "end_lineno", line),\n                column=getattr(expr, "col_offset", -1),\n                end_column=getattr(expr, "end_col_offset", -1),\n                snippet=_unparse(expr, self.source, 280), call_path=path,',
    "construction graph AST column")
new_annotate = '''    def _annotate_cut_features(self) -> None:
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
'''
updated[p] = apply_block(updated[p], "    def _annotate_cut_features(", "\n    def _connect_data_lineage(", new_annotate, "construction graph feature matching")

# Keep the Russian CLI documentation aligned with the newly exposed options.
p = "README_CADIO_UNIVERSAL_RU.md"
updated[p] = apply_once(updated[p],
    'python -m cadio optimize-cad model.py --out runs\\my_model --axis Y --section-axis X --min-wall 2 --steps 80 --max-axis-scale 1.8 --stations 5\n```\n\n## Тестирование',
    'python -m cadio optimize-cad model.py --out runs\\my_model --axis Y --section-axis X --min-wall 2 --steps 80 --max-axis-scale 1.8 --stations 5\n```\n\nДля независимого изменения размеров профилей используй `--optimize-sizes`; допуски можно задать через `--max-size-scale`, `--max-volume-change-percent`, а число сечений проверки зазоров — через `--clearance-stations`. Пример: `python -m cadio optimize-cad model.py --out runs\\my_model --axis Y --section-axis X --optimize-sizes --max-size-scale 1.5 --max-volume-change-percent 5 --clearance-stations 21`. По умолчанию CLI оставляет размерный режим выключенным и сохраняет площадь профиля.\n\n## Тестирование',
    "universal CLI documentation")

# 7) UI text/version inaccuracies present in the published files.
p = "webapp/static/universal.html"
updated[p] = apply_once(updated[p], '<label>??????????? ????????????<input id="restarts"', '<label>Перезапуски оптимизатора<input id="restarts"', "garbled Universal settings label")
p = "webapp/static/cadio.html"
updated[p] = apply_once(updated[p], 'CADio 0.5.1 · Semantic optimizer', 'Classic beam engine · 0.4.1', "classic engine version label")
updated[p] = apply_once(updated[p], 'CADio 0.5.1 — исследовательский оптимизатор.', 'CADio Classic 0.4.1 — исследовательский оптимизатор.', "classic engine footer version")
p = "webapp/static/index.html"
updated[p] = apply_once(updated[p], '<title>CAD Lab 0.3 — CadQuery Optimization Studio</title>', '<title>CAD Lab — CADio Universal 0.5.1</title>', "main page stale title")

# 8) Add regression coverage for same-line graph nodes and scope isolation.
p = "cadio_universal_test_suite.py"
updated[p] = apply_once(updated[p],
    'import math\nimport tempfile\nimport unittest',
    'import ast\nimport math\nimport tempfile\nimport unittest',
    "universal test ast import")
updated[p] = apply_once(updated[p],
    'from cadio.universal import (\n    _execute,',
    'from cadio.construction_graph import build_construction_graph\nfrom cadio.universal import (\n    _assignments,\n    _execute,\n    _numeric,',
    "universal graph and scope test imports")
regression_tests = '''\n\nclass ConstructionGraphRegressionTests(unittest.TestCase):
    def test_same_line_cut_and_profile_calls_are_matched_by_ast_column(self):
        source = """import cadquery as cq
base = cq.Workplane('XY').box(80, 60, 40)
tool_a = cq.Workplane('XY').circle(4).extrude(41, both=True); tool_b = cq.Workplane('XY').circle(6).extrude(41, both=True)
result = base.cut(tool_a); result = result.cut(tool_b)
"""
        graph = build_construction_graph(source)
        cuts = sorted(
            (node for node in graph["nodes"] if node.get("kind") == "operation" and node.get("operation") == "cut"),
            key=lambda node: node["column"],
        )
        self.assertEqual(len(cuts), 2)
        self.assertEqual([node["cut_feature"]["index"] for node in cuts], [0, 1])
        profiles = [node for node in graph["nodes"] if node.get("recognized_profile")]
        self.assertEqual(len(profiles), 2)
        self.assertEqual({node["profile_id"] for node in profiles}, {0, 1})

    def test_nested_function_locals_do_not_shadow_module_assignments(self):
        source = """import cadquery as cq
radius = 8
def make_tool():
    radius = 20
    return cq.Workplane('XY').circle(radius).extrude(50, both=True)
tool = cq.Workplane('XY').circle(radius).extrude(50, both=True)
"""
        tree = ast.parse(source)
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef))
        circles = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "circle"]
        local_call = min(circles, key=lambda node: node.lineno)
        module_call = max(circles, key=lambda node: node.lineno)
        self.assertEqual(_numeric(local_call.args[0], _assignments(tree, before=local_call)), 20.0)
        self.assertEqual(_numeric(module_call.args[0], _assignments(tree, before=module_call)), 8.0)
'''
updated[p] = apply_once(updated[p], '\n\nif __name__ == "__main__":', regression_tests + '\n\nif __name__ == "__main__":', "append construction graph regression tests")

# Registry mapping regression test.
p = "cadio/math_core/test_math_core.py"
updated[p] = apply_once(updated[p],
    '    def test_08_rejects_duplicate_ids(self):',
    '    def test_07b_mapping_profile_ids_use_values(self):\n        feature = FakeFeature(index=5, profile_ids={"ast-call-object": 17})\n        registry = FeatureRegistry.from_features([feature])\n        self.assertEqual(registry.by_id(5).profile_ids, (17,))\n\n    def test_08_rejects_duplicate_ids(self):',
    "feature registry mapping regression test")

# Write only after all expected source fragments have been validated.
BACKUP.mkdir(parents=True, exist_ok=False)
changed = [rel for rel in FILES if updated[rel] != original[rel]]
for rel in changed:
    shutil.copy2(ROOT / rel, BACKUP / (rel.replace("/", "__") + ".bak"))

try:
    for rel in changed:
        path = ROOT / rel
        bom, nl = meta[rel]
        out = updated[rel].replace("\n", nl).encode("utf-8")
        if bom:
            out = b"\xef\xbb\xbf" + out
        temp = path.with_suffix(path.suffix + ".review-tmp")
        temp.write_bytes(out)
        os.replace(temp, path)

    print("Изменены файлы:")
    for rel in changed:
        print("  -", rel)
    print("Резервные копии:", BACKUP)

    # Syntax check first.
    compile_targets = [
        "cadio/universal.py", "cadio/construction_graph.py", "cadio/baseline.py",
        "cadio/beam.py", "cadio/cli.py", "cadio/math_core/feature_registry.py",
        "cadio_universal_test_suite.py", "cadio/math_core/test_math_core.py",
        "webapp/server.py",
    ]
    subprocess.run([sys.executable, "-m", "py_compile", *compile_targets], cwd=ROOT, check=True)
    print("\nPY_COMPILE: OK")

    # Fast targeted regression tests before the complete test suite.
    subprocess.run([
        sys.executable, "-m", "unittest", "-v",
        "cadio_universal_test_suite.ConstructionGraphRegressionTests",
        "cadio.math_core.test_math_core",
    ], cwd=ROOT, check=True)
    print("\nTARGETED REGRESSION TESTS: OK")
except Exception:
    print("\nПроверка не прошла. Восстанавливаю исходные файлы из резервной копии...", file=sys.stderr)
    for rel in changed:
        backup_file = BACKUP / (rel.replace("/", "__") + ".bak")
        if backup_file.exists():
            shutil.copy2(backup_file, ROOT / rel)
    print("Откат выполнен; резервная копия сохранена:", BACKUP, file=sys.stderr)
    raise

print("\nПатч применён. Полный набор тестов запускай отдельно командой:")
print("python -m unittest -v cadio_test_suite.py cadlab_test_suite.py cadio_universal_test_suite.py cadio.math_core.test_math_core")
print("Скрипт не менял Git, origin, удалённый репозиторий или ветку main.")
'@
Set-Content -LiteralPath $PatchFile -Value $PythonPatch -Encoding UTF8
Write-Host "=== APPLY CADio AUDIT FIXES ===" -ForegroundColor Cyan
& $Python $PatchFile
if ($LASTEXITCODE -ne 0) { throw "Патч или регрессионные тесты завершились с ошибкой. Резервные копии сохранены в backups." }
Write-Host "`n=== ГОТОВО ===" -ForegroundColor Green
Write-Host "Теперь можно отдельно запускать полный набор тестов и затем сайт."
