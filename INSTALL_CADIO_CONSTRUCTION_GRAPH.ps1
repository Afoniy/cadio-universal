$ErrorActionPreference = 'Stop'
$ProjectRoot = (Get-Location).Path
if (-not (Test-Path (Join-Path $ProjectRoot 'cadio\universal.py'))) {
    throw "Открой PowerShell в корне проекта D:\cadquery_agent. Не найден cadio\universal.py в $ProjectRoot"
}
$Payload = Join-Path $PSScriptRoot 'payload'
foreach ($relative in @('cadio\construction_graph.py','webapp\static\tree.html','webapp\static\tree.css','webapp\static\tree.js')) {
    if (-not (Test-Path (Join-Path $Payload $relative))) { throw "В архиве отсутствует payload\$relative" }
}
$Python = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path $Python)) { $Python = 'python' }
$env:CADIO_GRAPH_PAYLOAD = $Payload
$Patch = @'
from __future__ import annotations
import ast, importlib, os, shutil, sys, time
from pathlib import Path

ROOT = Path.cwd().resolve()
PAYLOAD = Path(os.environ["CADIO_GRAPH_PAYLOAD"]).resolve()
SERVER = ROOT / "webapp" / "server.py"
UNIVERSAL_HTML = ROOT / "webapp" / "static" / "universal.html"
UNIVERSAL_JS = ROOT / "webapp" / "static" / "universal.js"
INDEX_HTML = ROOT / "webapp" / "static" / "index.html"
CADIO_HTML = ROOT / "webapp" / "static" / "cadio.html"
NEW_FILES = {
    ROOT / "cadio" / "construction_graph.py": PAYLOAD / "cadio" / "construction_graph.py",
    ROOT / "webapp" / "static" / "tree.html": PAYLOAD / "webapp" / "static" / "tree.html",
    ROOT / "webapp" / "static" / "tree.css": PAYLOAD / "webapp" / "static" / "tree.css",
    ROOT / "webapp" / "static" / "tree.js": PAYLOAD / "webapp" / "static" / "tree.js",
}
MODIFIED = [SERVER, UNIVERSAL_HTML, UNIVERSAL_JS, INDEX_HTML, CADIO_HTML]
for p in MODIFIED:
    if not p.is_file():
        raise SystemExit(f"ОШИБКА: не найден файл общего проекта: {p.relative_to(ROOT)}")
for target, payload in NEW_FILES.items():
    if not payload.is_file():
        raise SystemExit(f"ОШИБКА: не найден файл установочного payload: {payload}")
    if target.exists():
        raise SystemExit(f"ОШИБКА: файл уже существует; обновление/перезапись не выполнялась: {target.relative_to(ROOT)}")

original = {p: p.read_text(encoding="utf-8-sig") for p in MODIFIED}
patched = dict(original)

def need(condition, message):
    if not condition:
        raise RuntimeError(message)

def replace_once(text, old, new, label):
    count = text.count(old)
    need(count == 1, f"{label}: ожидалось ровно одно совпадение, найдено {count}. Изменения ещё не записывались.")
    return text.replace(old, new, 1)

# This add-on is designed for the FIX2 project that the user has installed.
engine = (ROOT / "cadio" / "universal.py").read_text(encoding="utf-8-sig")
need("optimize_sizes" in engine, "Не обнаружен режим независимой оптимизации размеров FIX2 в cadio/universal.py.")
need("optimize_sizes" in original[SERVER], "Не обнаружен параметр optimize_sizes в API сервера. Сначала требуется установленный FIX2.")
need('id="optimizeSizes"' in original[UNIVERSAL_HTML], "Не найден переключатель размеров FIX2 в universal.html.")
need("optimize_sizes:$('optimizeSizes').checked" in original[UNIVERSAL_JS], "Не найдено поле отправки FIX2 в universal.js.")

# 1) Backend import.
s = patched[SERVER]
import_anchor = "from cadio.universal import inspect_cut_features, optimize_cut_features, interpret_universal_prompt"
s = replace_once(s, import_anchor, import_anchor + "\nfrom cadio.construction_graph import build_construction_graph", "Импорт construction graph")

# 2) Bounded request model.
model_anchor = "class UniversalAnalyzeRequest(BaseModel):"
request_model = '''class ConstructionGraphRequest(BaseModel):
    code: str = Field(min_length=1, max_length=200_000)


'''
s = replace_once(s, model_anchor, request_model + model_anchor, "Pydantic-модель дерева")

# 3) Page and API routes. The endpoint parses AST only; it never calls exec().
route_anchor = '@app.get("/cadio/universal")'
page_route = '''@app.get("/cadio/tree")
def cadio_construction_tree_workspace() -> FileResponse:
    return FileResponse(STATIC_DIR / "tree.html")


'''
s = replace_once(s, route_anchor, page_route + route_anchor, "Страница дерева")
api_anchor = '@app.post("/api/cadio/universal/analyze")'
api_route = '''@app.post("/api/cadio/construction-graph")
def cadio_construction_graph(body: ConstructionGraphRequest) -> dict[str, Any]:
    try:
        return build_construction_graph(body.code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


'''
s = replace_once(s, api_anchor, api_route + api_anchor, "API дерева")
patched[SERVER] = s

# 4) Add entry points in all three existing project workspaces.
h = patched[UNIVERSAL_HTML]
universal_anchor = '<a href="/cadio">Classic beam engine ↗</a>'
h = replace_once(h, universal_anchor, universal_anchor + '<a id="constructionTreeLink" href="/cadio/tree">Дерево построения ↗</a>', "Навигация Universal Engine")
patched[UNIVERSAL_HTML] = h

h = patched[INDEX_HTML]
index_anchor = '<a class="hf-link" href="/cadio/universal">Universal Engine <span>↗</span></a>'
h = replace_once(h, index_anchor, index_anchor + '<a class="hf-link" href="/cadio/tree">Construction Tree <span>↗</span></a>', "Навигация главной страницы")
patched[INDEX_HTML] = h

h = patched[CADIO_HTML]
cadio_anchor = '<a href="/cadio/universal">Universal Engine ↗</a>'
h = replace_once(h, cadio_anchor, cadio_anchor + '<a href="/cadio/tree">Дерево построения ↗</a>', "Навигация CADio")
patched[CADIO_HTML] = h

# Transfer the current source editor text to the graph page in the same tab.
j = patched[UNIVERSAL_JS]
js_anchor = '// Load the known dataset example on the first page visit; this only fetches text.'
js_add = '''const constructionTreeLink = $('constructionTreeLink');
if (constructionTreeLink) constructionTreeLink.addEventListener('click', () => {
  try { sessionStorage.setItem('cadioConstructionGraphCode', $('code').value); } catch (_) {}
});
const constructionTreeReturnCode = (() => {
  try {
    const value = sessionStorage.getItem('cadioUniversalCode');
    if (value !== null) sessionStorage.removeItem('cadioUniversalCode');
    return value;
  } catch (_) { return null; }
})();

'''
j = replace_once(j, js_anchor, js_add + js_anchor, "Передача кода между Universal Engine и деревом")
default_load = "loadRow(32).catch(e=>status(`Сайт готов. Не удалось автоматически загрузить строку 32: ${e.message}`,'error'));"
return_load = '''if (constructionTreeReturnCode) {
  $('code').value = constructionTreeReturnCode;
  lastAnalysis = null;
  status('Код возвращён из дерева построения. Выполни анализ или продолжи оптимизацию.', 'success');
} else {
  loadRow(32).catch(e=>status(`Сайт готов. Не удалось автоматически загрузить строку 32: ${e.message}`,'error'));
}'''
j = replace_once(j, default_load, return_load, "Возврат исходного кода в Universal Engine")
patched[UNIVERSAL_JS] = j

# Preflight every edit before taking backups or writing project files.
for p in (SERVER,):
    compile(patched[p], str(p), "exec")
need('"/cadio/tree"' in patched[SERVER] and '"/api/cadio/construction-graph"' in patched[SERVER], "Маршруты дерева не зарегистрированы.")
need('id="constructionTreeLink"' in patched[UNIVERSAL_HTML], "Не добавлена ссылка на дерево из Universal Engine.")
need("cadioConstructionGraphCode" in patched[UNIVERSAL_JS] and "cadioUniversalCode" in patched[UNIVERSAL_JS], "Нет двусторонней передачи кода.")

stamp = time.strftime("%Y%m%d_%H%M%S")
backup_dir = ROOT / "backups" / f"construction_graph_{stamp}"
backup_dir.mkdir(parents=True, exist_ok=False)
for p in MODIFIED:
    dst = backup_dir / p.relative_to(ROOT)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p, dst)

all_targets = list(MODIFIED) + list(NEW_FILES)
old_bytes = {p: p.read_bytes() for p in MODIFIED}
created: list[Path] = []
written: list[Path] = []
try:
    for p, text in patched.items():
        tmp = p.with_suffix(p.suffix + ".cadio_graph_tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, p)
        written.append(p)
    for target, payload in NEW_FILES.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".cadio_graph_tmp")
        shutil.copy2(payload, tmp)
        os.replace(tmp, target)
        created.append(target)

    # Verify both parser and API route in the project's active Python environment.
    for p in [ROOT / "cadio" / "construction_graph.py", SERVER]:
        compile(p.read_text(encoding="utf-8-sig"), str(p), "exec")
    sys.path.insert(0, str(ROOT))
    importlib.invalidate_caches()
    if "cadio.construction_graph" in sys.modules:
        del sys.modules["cadio.construction_graph"]
    from cadio.construction_graph import build_construction_graph
    sample = '''import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 30)
tool = cq.Workplane("XY").circle(8).extrude(31, both=True)
result = base.cut(tool)
'''
    graph = build_construction_graph(sample)
    need(graph["summary"]["cadquery_operation_count"] >= 4, "Проверка построения графа не обнаружила операции CadQuery.")
    need(graph["summary"]["recognized_cut_feature_count"] == 1, "Проверка связи распознанного профиля с cut не прошла.")
    need(graph["execution_performed"] is False, "Граф не должен исполнять исходный код.")

    from fastapi.testclient import TestClient
    from webapp.server import app
    client = TestClient(app)
    page = client.get("/cadio/tree")
    need(page.status_code == 200, f"Страница дерева вернула HTTP {page.status_code}.")
    response = client.post("/api/cadio/construction-graph", json={"code": sample})
    need(response.status_code == 200, f"API дерева вернул HTTP {response.status_code}: {response.text[:500]}")
    need(response.json().get("summary", {}).get("recognized_cut_feature_count") == 1, "API вернул неверное число распознанных вырезов.")
except Exception:
    for p in reversed(created):
        try: p.unlink(missing_ok=True)
        except Exception: pass
    for p in reversed(written):
        try: p.write_bytes(old_bytes[p])
        except Exception: pass
    raise

print("\nCADio Construction Graph установлен и интегрирован.")
print(f"Резервные копии: {backup_dir}")
print("Добавлено:")
for p in NEW_FILES: print(" -", p.relative_to(ROOT))
print("Изменено:")
for p in MODIFIED: print(" -", p.relative_to(ROOT))
print(f"Проверка AST: {graph['summary']['node_count']} узлов, {graph['summary']['edge_count']} связей, 1 распознанный cut.")
print("Проверка FastAPI: GET /cadio/tree и POST /api/cadio/construction-graph — OK.")
print("Исходный CAD-код для построения графа не исполняется.")
'@
$PatchFile = Join-Path $env:TEMP ("cadio_construction_graph_" + [guid]::NewGuid().ToString("N") + ".py")
[System.IO.File]::WriteAllText($PatchFile, $Patch, [System.Text.UTF8Encoding]::new($false))
try {
    & $Python $PatchFile
    if ($LASTEXITCODE -ne 0) { throw "Установщик завершился с ошибкой (код $LASTEXITCODE)." }
}
finally {
    if (Test-Path $PatchFile) { Remove-Item $PatchFile -Force -ErrorAction SilentlyContinue }
    Remove-Item Env:CADIO_GRAPH_PAYLOAD -ErrorAction SilentlyContinue
}
Write-Host "`nОткрой: http://127.0.0.1:8000/cadio/tree" -ForegroundColor Green
