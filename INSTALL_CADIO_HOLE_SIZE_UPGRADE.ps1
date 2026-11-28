$ErrorActionPreference = 'Stop'
$ProjectRoot = (Get-Location).Path
if (-not (Test-Path (Join-Path $ProjectRoot 'cadio\universal.py'))) {
    throw "Открой PowerShell в корне проекта D:\cadquery_agent. Не найден cadio\universal.py в $ProjectRoot"
}
$Python = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path $Python)) { $Python = 'python' }
$Patch = @'
from __future__ import annotations
import ast, os, re, shutil, sys, time
from pathlib import Path

ROOT = Path.cwd().resolve()
TARGETS = [
    ROOT / "cadio" / "universal.py",
    ROOT / "webapp" / "server.py",
    ROOT / "webapp" / "static" / "universal.html",
    ROOT / "webapp" / "static" / "universal.js",
]
for p in TARGETS:
    if not p.is_file():
        raise SystemExit(f"ОШИБКА: не найден файл проекта: {p}")

original = {p: p.read_text(encoding="utf-8-sig") for p in TARGETS}
patched = dict(original)

def need(cond, message):
    if not cond:
        raise RuntimeError(message)

def replace_once(text, old, new, label, count=1):
    n = text.count(old)
    need(n == count, f"{label}: ожидалось совпадений {count}, найдено {n}; файлы не изменены.")
    return text.replace(old, new, count)

def add_function_kwargs(source, func_name, args_text, return_marker):
    tree = ast.parse(source)
    fn = next((n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func_name), None)
    need(fn is not None, f"Не найдена функция {func_name}().")
    lines = source.splitlines(keepends=True)
    header_start = sum(len(line) for line in lines[:fn.lineno - 1])
    marker = return_marker
    header_marker = source.find(marker, header_start)
    need(header_marker >= 0, f"Не удалось найти конец сигнатуры {func_name}().")
    # Include the closing ')' contained in return_marker, then preserve the
    # return annotation exactly as it was.
    header_end = header_marker + 1
    header = source[header_start:header_end]
    if any(re.search(r"\b" + re.escape(x.split(":")[0].strip()) + r"\s*:", header) for x in args_text.splitlines() if x.strip()):
        return source
    # Insert keyword-only options before the last ')' and ensure a separator.
    close = header.rfind(")")
    need(close >= 0, f"Не найдена закрывающая скобка сигнатуры {func_name}().")
    before = header[:close].rstrip()
    if before and not before.endswith(","):
        before += ","
    add = "\n" + args_text.rstrip() + "\n"
    new_header = before + add + header[close:]
    updated = source[:header_start] + new_header + source[header_end:]
    ast.parse(updated)
    return updated

# ------------------------------------------------------------------
# 1) universal.py: add an independent isotropic size variable per profile.
#    Existing aspect variable remains determinant-one, so size and shape are
#    independent: sx=exp(size+aspect), sy=exp(size-aspect).
# ------------------------------------------------------------------
u = patched[TARGETS[0]]
u = add_function_kwargs(
    u, "_parameterize", "    optimize_sizes: bool = False,", ") -> str:"
)
u = add_function_kwargs(
    u, "optimize_cut_features",
    "    optimize_sizes: bool = False,\n    max_size_scale: float = 1.5,\n    max_volume_change_percent: float = 5.0,",
    ") -> dict[str, Any]:"
)

# Generic complete-tool B-Rep transform: the size log is optional so old
# area-preserving mode remains bit-for-bit compatible at size_log=0.
u = replace_once(
    u,
    '"def cadio_affine_cut_tool(tool, aspect_log, plane_name=\'XY\'):",',
    '"def cadio_affine_cut_tool(tool, aspect_log, plane_name=\'XY\', size_log=0.0):",',
    "affine helper signature"
)
u = replace_once(
    u,
    '"    sx = math.exp(float(aspect_log)); sy = math.exp(-float(aspect_log))",',
    '"    sx = math.exp(float(size_log) + float(aspect_log)); sy = math.exp(float(size_log) - float(aspect_log))",',
    "affine helper scale"
)

# Direct holes and ordinary sketch profiles: introduce isotropic size scaling
# without changing the old equal-area branch.
old_aspect_pid = '            sx, sy = f"math.exp(cadio_aspect_{pid})", f"math.exp(-cadio_aspect_{pid})"'
new_aspect_pid = '''            if optimize_sizes:
                sx, sy = f"math.exp(cadio_size_{pid} + cadio_aspect_{pid})", f"math.exp(cadio_size_{pid} - cadio_aspect_{pid})"
            else:
                sx, sy = f"math.exp(cadio_aspect_{pid})", f"math.exp(-cadio_aspect_{pid})"'''
u = replace_once(u, old_aspect_pid, new_aspect_pid, "direct-hole scale")
old_aspect_profile = '            sx, sy = f"math.exp(cadio_aspect_{profile_id})", f"math.exp(-cadio_aspect_{profile_id})"'
new_aspect_profile = '''            if optimize_sizes:
                sx, sy = f"math.exp(cadio_size_{profile_id} + cadio_aspect_{profile_id})", f"math.exp(cadio_size_{profile_id} - cadio_aspect_{profile_id})"
            else:
                sx, sy = f"math.exp(cadio_aspect_{profile_id})", f"math.exp(-cadio_aspect_{profile_id})"'''
u = replace_once(u, old_aspect_profile, new_aspect_profile, "sketch-profile scale")
# slot2D was intentionally area-preserving in the original affine mode.
# In size mode, scale its long axis and width independently instead.
old_slot = '''                diameter_scale = sx if abs(angle % 180.0 - 90.0) < 1e-7 else sy
                new_d = f"(({diameter_expr}) * {diameter_scale})"
                area = f"((({length_expr}) - ({diameter_expr})) * ({diameter_expr}) + math.pi * ({diameter_expr})**2 / 4.0)"
                new_l = f"((({area}) - math.pi * ({new_d})**2 / 4.0) / ({new_d}) + ({new_d}))"'''
new_slot = '''                if optimize_sizes:
                    along_scale = sy if abs(angle % 180.0 - 90.0) < 1e-7 else sx
                    diameter_scale = sx if abs(angle % 180.0 - 90.0) < 1e-7 else sy
                    new_d = f"(({diameter_expr}) * ({diameter_scale}))"
                    new_l = f"(({length_expr}) * ({along_scale}))"
                else:
                    diameter_scale = sx if abs(angle % 180.0 - 90.0) < 1e-7 else sy
                    new_d = f"(({diameter_expr}) * {diameter_scale})"
                    area = f"((({length_expr}) - ({diameter_expr})) * ({diameter_expr}) + math.pi * ({diameter_expr})**2 / 4.0)"
                    new_l = f"((({area}) - math.pi * ({new_d})**2 / 4.0) / ({new_d}) + ({new_d}))"'''
u = replace_once(u, old_slot, new_slot, "slot2D independent size law")

# Keep the optimizer documentation consistent with its two volume policies.
u = u.replace(
    """    Each 2D profile is transformed by diag(exp(a), exp(-a)), determinant one.
    Thus its analytic area is preserved. The real B-Rep volume is still checked
    on every candidate; overlapping tools, depth interactions or topology
    changes that alter volume are rejected. The objective is a sampled mean
    central cross-section second moment, not a load-specific FEA result.""",
    """    In legacy mode each profile uses a determinant-one aspect transform and
    preserves nominal profile area. In size mode, every recognized profile has
    independent isotropic-size and aspect variables; the real B-Rep volume is
    bounded by max_volume_change_percent. Every candidate is rebuilt from the
    original source and checked for B-Rep validity, bbox, solid count and
    sampled wall clearance. The objective is a sampled mean central section
    second moment, not a load-specific FEA result."""
)


# Pass size_log into generic full-tool transforms (arc/polar paths). The
# code is changed in the two exact call templates used by the current engine.
old_generic_pos = '                edits.append((b, b, f"), cadio_shift_u_{feature.index}, cadio_shift_v_{feature.index}, {feature.plane!r}), cadio_aspect_{pid}, {feature.plane!r})"))'
new_generic_pos = '''                size_arg = f", cadio_size_{pid}" if optimize_sizes else ""
                edits.append((b, b, f"), cadio_shift_u_{feature.index}, cadio_shift_v_{feature.index}, {feature.plane!r}), cadio_aspect_{pid}, {feature.plane!r}{size_arg})"))'''
generic_pos_count = u.count(old_generic_pos)
need(generic_pos_count in (1, 2), f"generic positioned cutter: ожидалось 1 или 2 совпадения, найдено {generic_pos_count}; файлы не изменены.")
u = u.replace(old_generic_pos, new_generic_pos)
old_generic = '                edits.append((b, b, f"), cadio_aspect_{pid}, {feature.plane!r})"))'
new_generic = '''                size_arg = f", cadio_size_{pid}" if optimize_sizes else ""
                edits.append((b, b, f"), cadio_aspect_{pid}, {feature.plane!r}{size_arg})"))'''
generic_count = u.count(old_generic)
need(generic_count in (1, 2), f"generic cutter: ожидалось 1 или 2 совпадения, найдено {generic_count}; файлы не изменены.")
u = u.replace(old_generic, new_generic)
# A sampled wall-thickness violation must not be considered a feasible result.
u = replace_once(
    u,
    '"constraint_violation_mm": violation, "valid": True,',
    '"constraint_violation_mm": violation, "valid": violation <= 1e-5,',
    "sampled wall hard acceptance",
)
u = replace_once(
    u,
    'raise ValueError(f"Изменился объём материала на {volume_error * 100:.6g}% (допуск {volume_tolerance * 100:.6g}%).")',
    'raise ValueError(f"Изменился объём материала на {volume_error * 100:.6g}% (допуск {effective_volume_tolerance * 100:.6g}%).")',
    "active volume tolerance diagnostic",
)

# The size variables are added to the numerical vector before position vars.
old_dims = '''    n_profiles = len(profile_ids)
    n_positions = len(features) if optimize_positions else 0
    n_vars = n_profiles + 2 * n_positions
    bounds: list[tuple[float, float]] = [(-math.log(max_aspect_ratio), math.log(max_aspect_ratio))] * n_profiles'''
new_dims = '''    n_profiles = len(profile_ids)
    n_positions = len(features) if optimize_positions else 0
    profile_vars_per = 2 if optimize_sizes else 1
    n_vars = profile_vars_per * n_profiles + 2 * n_positions
    bounds: list[tuple[float, float]] = []
    for _ in profile_ids:
        if optimize_sizes:
            bounds.append((-math.log(max_size_scale), math.log(max_size_scale)))
        bounds.append((-math.log(max_aspect_ratio), math.log(max_aspect_ratio)))'''
u = replace_once(u, old_dims, new_dims, "profile parameter vector")

old_decode = '''        for pid in profile_ids:
            aspect = float(x[cursor]); cursor += 1
            params[f"cadio_aspect_{pid}"] = aspect
            spec = profile_specs[pid]
            profile_rows.append({
                "profile_id": pid, "profile_type": spec["kind"], "source_line": spec["line"],
                "feature_ids": sorted(spec["feature_ids"]), "aspect_log": aspect,
                "scale_u": math.exp(aspect), "scale_v": math.exp(-aspect),
            })'''
new_decode = '''        for pid in profile_ids:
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
            })'''
u = replace_once(u, old_decode, new_decode, "parameter decoder")

# Wire the option into _parameterize call and compute a single explicit
# volume guard. Legacy mode retains the tiny original volume tolerance.
u = replace_once(
    u,
    'parameterized = _parameterize(source, features, optimize_positions=optimize_positions)',
    'parameterized = _parameterize(source, features, optimize_positions=optimize_positions, optimize_sizes=optimize_sizes)',
    "parameterized source builder"
)
# Insert option validation after the existing volume-tolerance validation.
validation_anchor = '    if not math.isfinite(float(volume_tolerance)) or not 0 < volume_tolerance <= 1e-2:\n        raise ValueError("volume_tolerance должен быть в диапазоне (0, 0.01].")'
if validation_anchor in u:
    u = replace_once(u, validation_anchor, validation_anchor + '''
    if not math.isfinite(float(max_size_scale)) or not 1.0 < max_size_scale <= 3.0:
        raise ValueError("max_size_scale должен быть в диапазоне (1, 3].")
    if not math.isfinite(float(max_volume_change_percent)) or not 0.0 < max_volume_change_percent <= 25.0:
        raise ValueError("max_volume_change_percent должен быть в диапазоне (0, 25].")
    effective_volume_tolerance = (max_volume_change_percent / 100.0) if optimize_sizes else volume_tolerance''', "size/volume validation")
else:
    # Current local project may have changed the validation wording. Anchor on
    # the volume_tolerance argument's existence and place checks before AST parse.
    fnpos = u.find("def optimize_cut_features(")
    bodypos = u.find("    features = extract_cut_features(source)", fnpos)
    need(fnpos >= 0 and bodypos > fnpos, "Не найдено место проверки параметров в optimize_cut_features().")
    add = '''    if not math.isfinite(float(max_size_scale)) or not 1.0 < max_size_scale <= 3.0:
        raise ValueError("max_size_scale должен быть в диапазоне (1, 3].")
    if not math.isfinite(float(max_volume_change_percent)) or not 0.0 < max_volume_change_percent <= 25.0:
        raise ValueError("max_volume_change_percent должен быть в диапазоне (0, 25].")
    effective_volume_tolerance = (max_volume_change_percent / 100.0) if optimize_sizes else volume_tolerance

'''
    u = u[:bodypos] + add + u[bodypos:]

# Replace exactly the two hard volume checks. Other volume references are
# reporting only and must keep their original meaning.
u = replace_once(u, 'if volume_error > volume_tolerance:', 'if volume_error > effective_volume_tolerance:', "candidate volume guard")
u = replace_once(u, 'if best_volume_error > volume_tolerance:', 'if best_volume_error > effective_volume_tolerance:', "final volume guard")
u = replace_once(
    u,
    'raise RuntimeError("Финальная CAD-модель не сохранила исходный объём в установленном допуске.")',
    'raise RuntimeError(f"Финальная CAD-модель изменила объём материала на {best_volume_error * 100:.6g}% (допуск {effective_volume_tolerance * 100:.6g}%).")',
    "final volume diagnostic"
)
# Error messages should report the active policy.
u = u.replace('{volume_tolerance * 100.0:.6g}%', '{effective_volume_tolerance * 100.0:.6g}%')
u = replace_once(
    u,
    '"min_wall_mm": min_wall_mm, "preserve_volume": True, "volume_tolerance_percent": volume_tolerance * 100.0,',
    '"min_wall_mm": min_wall_mm, "optimize_sizes": optimize_sizes, "max_size_scale": max_size_scale, "max_volume_change_percent": max_volume_change_percent, "preserve_volume": not optimize_sizes, "volume_tolerance_percent": effective_volume_tolerance * 100.0,',
    "optimization settings report"
)
# Rebuild parameter mapping from the winning independent size variables.
old_best = '''    for row in best_record["profile_parameters"]:
        best_params[f"cadio_aspect_{row['profile_id']}"] = row["aspect_log"]'''
new_best = '''    for row in best_record["profile_parameters"]:
        if optimize_sizes:
            best_params[f"cadio_size_{row['profile_id']}"] = row["size_log"]
        best_params[f"cadio_aspect_{row['profile_id']}"] = row["aspect_log"]'''
u = replace_once(u, old_best, new_best, "final parameter rebuild")
# Make report explicit and non-misleading.
u = u.replace('"engine": "semantic_affine_cut_feature_optimizer",', '"engine": "constrained_size_and_shape_cut_feature_optimizer",')
u = u.replace('"independent_profile_parameters": n_profiles, "cut_operations": len(features),',
              '"independent_profile_parameters": n_profiles, "search_variables": n_vars, "cut_operations": len(features),')
# Make the exported best.py independent of the optimizer's internal namespace.
old_output = '''    (out / "initial.py").write_text(source, encoding="utf-8")
    (out / "best.py").write_text(parameterized, encoding="utf-8")
    best_shape = _execute(parameterized, best_params)'''
new_output = '''    (out / "initial.py").write_text(source, encoding="utf-8")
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
    best_shape = _execute(parameterized, best_params)'''
u = replace_once(u, old_output, new_output, "standalone optimized source export")

patched[TARGETS[0]] = u

# ------------------------------------------------------------------
# 2) server.py: expose safe bounded inputs and pass them to the engine.
# ------------------------------------------------------------------
s = patched[TARGETS[1]]
field_anchor = '    objective_stations: int = Field(default=5, ge=3, le=21)'
s = replace_once(s, field_anchor, field_anchor + '''
    optimize_sizes: bool = True
    max_size_scale: float = Field(default=1.5, gt=1.0, le=3.0)
    max_volume_change_percent: float = Field(default=5.0, gt=0.0, le=25.0)''', "API size parameters")
call_anchor = '            objective_stations=body.objective_stations,'
s = replace_once(s, call_anchor, call_anchor + '''
            optimize_sizes=body.optimize_sizes,
            max_size_scale=body.max_size_scale,
            max_volume_change_percent=body.max_volume_change_percent,''', "optimizer API forwarding")
patched[TARGETS[1]] = s

# ------------------------------------------------------------------
# 3) UI: make independent hole-size optimization the default, while offering
#    a one-click return to the original equal-volume mode.
# ------------------------------------------------------------------
h = patched[TARGETS[2]]
h = replace_once(
    h,
    'Максимизировать центральный момент инерции и изгибную жёсткость. Сохранить объём материала и внешние габариты. Минимальная толщина стенки 2 мм.',
    'Максимизировать центральный момент инерции относительно выбранной оси. Сохранить внешние габариты. Оптимизировать размеры и форму отверстий. Минимальная толщина стенки 2 мм.',
    "default optimization prompt"
)
ui_anchor = '        <label class="position-toggle"><input id="optimizePositions" type="checkbox">'
size_ui = '''        <div class="settings-grid size-settings">
          <label class="position-toggle"><input id="optimizeSizes" type="checkbox" checked><span>Оптимизировать радиусы, диаметры и размеры профилей</span></label>
          <label>Макс. изменение размера<input id="maxSizeScale" type="number" min="1.01" max="3" step="0.05" value="1.5"></label>
          <label>Допуск изменения объёма, %<input id="maxVolumeChange" type="number" min="0.1" max="25" step="0.5" value="5"></label>
        </div>
        <p class="small-section">Когда оптимизация размеров включена, общий масштаб каждого отверстия меняется независимо от его формы; изменение объёма материала ограничено заданным процентом. Сними галочку, чтобы вернуться к режиму сохранения объёма.</p>
'''
h = replace_once(h, ui_anchor, size_ui + ui_anchor, "size controls UI")
h = h.replace('Оптимизируются только явно распознанные 2D-профили cut-инструментов.', 'Размер и форма автоматически меняются у распознанных 2D-профилей и прямых отверстий; произвольные нераспознанные Python/CadQuery-конструкции не переписываются.')
patched[TARGETS[2]] = h

# ------------------------------------------------------------------
# 4) JS: send size/volume controls with the optimization request.
# ------------------------------------------------------------------
j = patched[TARGETS[3]]
js_anchor = "objective_stations:Number($('stations').value),"
js_add = "objective_stations:Number($('stations').value),optimize_sizes:$('optimizeSizes').checked,max_size_scale:Number($('maxSizeScale').value),max_volume_change_percent:Number($('maxVolumeChange').value),"
j = replace_once(j, js_anchor, js_add, "JS request payload")
j = j.replace('Оптимизация запущена. Каждый кандидат перестраивается через CadQuery/OpenCascade и проходит проверки объёма, габаритов и зазоров…', 'Оптимизация запущена. Каждый кандидат заново строится через CadQuery/OpenCascade; проверяются B-Rep, габариты, допустимый объём и выборочные зазоры…')
patched[TARGETS[3]] = j

# Final preflight: no files are written until every edit and Python syntax
# compilation succeeds.
for p in (TARGETS[0], TARGETS[1]):
    compile(patched[p], str(p), "exec")
need('id="optimizeSizes"' in patched[TARGETS[2]], "В HTML отсутствует переключатель размеров.")
need("optimize_sizes:$('optimizeSizes').checked" in patched[TARGETS[3]], "JS не отправляет флаг optimize_sizes.")
need("optimize_sizes=body.optimize_sizes" in patched[TARGETS[1]], "Backend не передаёт optimize_sizes.")

stamp = time.strftime("%Y%m%d_%H%M%S")
backup_dir = ROOT / "backups" / f"hole_size_upgrade_{stamp}"
backup_dir.mkdir(parents=True, exist_ok=False)
for p in TARGETS:
    dst = backup_dir / p.relative_to(ROOT)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p, dst)

written = []
try:
    for p in TARGETS:
        tmp = p.with_suffix(p.suffix + ".cadio_tmp")
        tmp.write_text(patched[p], encoding="utf-8", newline="\n")
        os.replace(tmp, p)
        written.append(p)
except Exception:
    for p in written:
        p.write_text(original[p], encoding="utf-8", newline="\n")
    raise

print("\nCADio: обновление режима оптимизации размеров отверстий установлено.")
print(f"Резервные копии: {backup_dir}")
print("Изменены:")
for p in TARGETS: print(" -", p.relative_to(ROOT))
print("\nНовый режим по умолчанию:")
print(" - независимый размер + aspect для каждого распознанного профиля;")
print(" - максимальное изменение размера: 1.5x;")
print(" - допустимое изменение объёма: ±5%;")
print(" - прежний режим сохранения объёма: снимите галочку в интерфейсе.")
print("\nСинтаксис Python проверен. Полный запуск CadQuery/веб-сервера и проверка модели выполняются локально.")
'@
$PatchFile = Join-Path $env:TEMP ("cadio_hole_size_patch_" + [guid]::NewGuid().ToString("N") + ".py")
[System.IO.File]::WriteAllText($PatchFile, $Patch, [System.Text.UTF8Encoding]::new($false))
try {
    & $Python $PatchFile
    if ($LASTEXITCODE -ne 0) { throw "Установщик завершился с ошибкой (код $LASTEXITCODE)." }
}
finally {
    if (Test-Path $PatchFile) { Remove-Item $PatchFile -Force -ErrorAction SilentlyContinue }
}
Write-Host "`nСледующий запуск сайта:" -ForegroundColor Cyan
Write-Host "python -m uvicorn webapp.server:app --host 127.0.0.1 --port 8000" -ForegroundColor Green
