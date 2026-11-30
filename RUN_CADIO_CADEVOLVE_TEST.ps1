#requires -Version 5.1
$ErrorActionPreference = 'Stop'
Set-Location D:\cadquery_agent

$Python = 'D:\cadquery_agent\venv\Scripts\python.exe'
if (-not (Test-Path $Python)) {
    $Python = (Get-Command python -ErrorAction Stop).Source
}

$TestFile = Join-Path $env:TEMP 'test_cadio_cadevolve_priority.py'
$PythonTest = @'
from __future__ import annotations

"""Dataset-driven CADio geometry-priority regression test.

Scans real CADEvolve rows and selects models with at least two independent,
plain cut(tool) features (one supported 2-D profile per tool). It then:
  1. applies a small, deterministic size+position perturbation through CADio's
     own _parameterize() path and executes the modified CadQuery source;
  2. verifies B-Rep, solid count, bounding box, sampled outer contours in three
     directions, and that internal cut contours actually changed;
  3. runs optimize_cut_features() on the same real dataset model and verifies
     the optimizer's final geometry and constraints.

Dataset code is still Python code. The static preflight is NOT a sandbox.
Execution requires typing EXECUTE at the prompt.
"""

import argparse
import ast
import json
import math
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import cadquery as cq
import numpy as np
from scipy.optimize import linear_sum_assignment
from scipy.spatial import cKDTree

from webapp.compatibility import validate_source
from webapp.server import DATASET, get_dataset_rows
from cadio.universal import (
    _classify_section_wires,
    _execute,
    _parameterize,
    _section_measure,
    extract_cut_features,
    inspect_cut_features,
    optimize_cut_features,
)

SUPPORTED_SINGLE_PROFILE_TYPES = {"circle", "rect", "ellipse", "slot2D", "polygon"}
AXIS_INFO = {
    "X": (0, "xmin", "xmax", (1.0, 0.0, 0.0)),
    "Y": (1, "ymin", "ymax", (0.0, 1.0, 0.0)),
    "Z": (2, "zmin", "zmax", (0.0, 0.0, 1.0)),
}
SECTION_FRACTIONS = (0.11, 0.23, 0.37, 0.50, 0.63, 0.77, 0.89)
OUTER_CONTOUR_TOLERANCE_MM = 0.12
INTERNAL_CHANGE_TOLERANCE_MM = 0.005
BBOX_TOLERANCE_MM = 0.05


def log(message: str) -> None:
    print(message, flush=True)


def has_final_result_variable(source: str) -> bool:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id in {"result", "part", "model"}:
                    return True
    return False


def is_dataset_candidate(code: str) -> tuple[bool, str, dict[str, Any] | None]:
    """AST-only eligibility filter; does not execute the model."""
    try:
        validate_source(code)
    except Exception as exc:
        return False, f"preflight: {type(exc).__name__}: {exc}", None

    if not has_final_result_variable(code):
        return False, "нет итоговой переменной result/part/model на уровне модуля", None

    analysis = inspect_cut_features(code)
    if not analysis.get("optimization_supported"):
        return False, analysis.get("reason") or analysis.get("error") or "Universal static analysis отказал", analysis

    public_features = analysis.get("cut_features") or []
    if len(public_features) < 2:
        return False, "нужно минимум два независимых cut-инструмента", analysis

    planes = set()
    profile_ids = set()
    for feature in public_features:
        if feature.get("operation") != "cut" or feature.get("parameter_kind") != "tool":
            return False, "требуются только cut(tool), без direct hole/cutBlind/cutThruAll", analysis
        if feature.get("boolean_composition"):
            return False, "составной Boolean-инструмент исключён из теста независимого сдвига", analysis
        planes.add(feature.get("plane"))
        profiles = feature.get("profiles") or []
        if len(profiles) != 1:
            return False, "для независимой проверки требуется ровно один профиль на один cut-инструмент", analysis
        profile = profiles[0]
        if profile.get("type") not in SUPPORTED_SINGLE_PROFILE_TYPES:
            return False, f"неподдерживаемый тип профиля для приоритетного теста: {profile.get('type')}", analysis
        if profile.get("profile_id") is None:
            return False, "у профиля отсутствует независимый profile_id", analysis
        profile_ids.add(profile["profile_id"])

    if len(planes) != 1 or None in planes:
        return False, "для сопоставимого сечения нужна одна общая рабочая плоскость", analysis
    if len(profile_ids) < 2:
        return False, "не найдено минимум два независимых профиля", analysis

    try:
        features = extract_cut_features(code)
        if any(feature.helper_call is not None for feature in features):
            return False, "helper-returned cutter исключён: нужен отдельный обычный cut(tool) для независимого сдвига", analysis
        if len({feature.profile_ids[id(feature.profile_calls[0])] for feature in features}) != len(features):
            return False, "несколько cut-операций используют один и тот же AST-профиль; независимость сдвига не подтверждена", analysis
        parameterized = _parameterize(
            code, features, optimize_positions=True, optimize_sizes=True
        )
        compile(parameterized, "<cadio-dataset-parameterized>", "exec")
    except Exception as exc:
        return False, f"проверка rewrite: {type(exc).__name__}: {exc}", analysis

    return True, "eligible", analysis


def bbox_tuple(shape) -> tuple[float, ...]:
    bb = shape.BoundingBox()
    return (
        float(bb.xmin), float(bb.xmax),
        float(bb.ymin), float(bb.ymax),
        float(bb.zmin), float(bb.zmax),
    )


def bbox_error(a, b) -> float:
    return max(abs(x - y) for x, y in zip(bbox_tuple(a), bbox_tuple(b)))


def check_basic_shape(shape, label: str) -> None:
    if not shape.isValid():
        raise AssertionError(f"{label}: невалидная B-Rep")
    solids = shape.Solids()
    if len(solids) != 1:
        raise AssertionError(f"{label}: ожидалось одно твёрдое тело, получено {len(solids)}")
    if not math.isfinite(float(shape.Volume())) or float(shape.Volume()) <= 0:
        raise AssertionError(f"{label}: некорректный объём")


def wire_cloud(wire) -> np.ndarray:
    """Dense 3-D samples of a closed section wire for contour comparison."""
    points: list[tuple[float, float, float]] = []
    for edge in wire.Edges():
        length = max(float(edge.Length()), 1e-6)
        count = max(24, min(500, int(math.ceil(length / 0.35))))
        for k in range(count):
            p = edge.positionAt(float(k) / count)
            points.append((float(p.x), float(p.y), float(p.z)))
    if not points:
        vertices = wire.Vertices()
        points = [(float(v.Center().x), float(v.Center().y), float(v.Center().z)) for v in vertices]
    if not points:
        raise AssertionError("Не удалось дискретизировать контур поперечного сечения")
    return np.asarray(points, dtype=float)


def directed_cloud_distance(a: np.ndarray, b: np.ndarray) -> float:
    return float(cKDTree(b).query(a, k=1)[0].max())


def hausdorff_cloud_distance(a: np.ndarray, b: np.ndarray) -> float:
    return max(directed_cloud_distance(a, b), directed_cloud_distance(b, a))


def match_wire_clouds(left: list[np.ndarray], right: list[np.ndarray]) -> tuple[float, list[float]]:
    if len(left) != len(right):
        raise AssertionError(f"изменилось число контуров: {len(left)} -> {len(right)}")
    if not left:
        return 0.0, []
    cost = np.zeros((len(left), len(right)), dtype=float)
    for i, a in enumerate(left):
        for j, b in enumerate(right):
            cost[i, j] = hausdorff_cloud_distance(a, b)
    rows, cols = linear_sum_assignment(cost)
    distances = [float(cost[i, j]) for i, j in zip(rows, cols)]
    return max(distances, default=0.0), distances


def section_contours(shape, axes: tuple[str, ...] = ("X", "Y", "Z")) -> dict[tuple[str, float], dict[str, Any]]:
    bb = shape.BoundingBox()
    center = [
        (float(bb.xmin) + float(bb.xmax)) / 2.0,
        (float(bb.ymin) + float(bb.ymax)) / 2.0,
        (float(bb.zmin) + float(bb.zmax)) / 2.0,
    ]
    records: dict[tuple[str, float], dict[str, Any]] = {}
    for axis in axes:
        coord, lo_name, hi_name, normal = AXIS_INFO[axis]
        lo, hi = float(getattr(bb, lo_name)), float(getattr(bb, hi_name))
        if hi - lo <= 1e-6:
            continue
        for fraction in SECTION_FRACTIONS:
            point = list(center)
            point[coord] = lo + fraction * (hi - lo)
            section = cq.Workplane(cq.Plane(origin=tuple(point), normal=normal)).add(shape).section()
            wires = section.wires().vals()
            if not wires:
                records[(axis, fraction)] = {"all": [], "outer": []}
                continue
            regions, _clearance = _classify_section_wires(wires)
            outer_wires = [face.outerWire() for face in regions]
            records[(axis, fraction)] = {
                "all": [wire_cloud(w) for w in wires],
                "outer": [wire_cloud(w) for w in outer_wires],
            }
    return records


def compare_external_contours(original, changed) -> tuple[float, int]:
    a = section_contours(original, ("X", "Y", "Z"))
    b = section_contours(changed, ("X", "Y", "Z"))
    common = sorted(set(a) & set(b))
    worst = 0.0
    checked = 0
    for key in common:
        left = a[key]["outer"]
        right = b[key]["outer"]
        if not left and not right:
            continue
        distance, _ = match_wire_clouds(left, right)
        worst = max(worst, distance)
        checked += 1
    if checked < 3:
        raise AssertionError("недостаточно общих сечений для проверки внешнего контура")
    return worst, checked


def detect_internal_contour_change(original, changed, section_axis: str) -> tuple[float, int]:
    a = section_contours(original, (section_axis,))
    b = section_contours(changed, (section_axis,))
    worst = 0.0
    changed_count = 0
    for key in sorted(set(a) & set(b)):
        left = a[key]["all"]
        right = b[key]["all"]
        if not left and not right:
            continue
        distance, _ = match_wire_clouds(left, right)
        worst = max(worst, distance)
        if distance > INTERNAL_CHANGE_TOLERANCE_MM:
            changed_count += 1
    return worst, changed_count


def make_probe_parameters(features) -> tuple[dict[str, float], dict[int, tuple[float, float]]]:
    profile_ids = sorted({
        feature.profile_ids[id(call)]
        for feature in features
        for call in feature.profile_calls
    })
    params: dict[str, float] = {}
    expected_scales: dict[int, tuple[float, float]] = {}
    for index, profile_id in enumerate(profile_ids):
        size_log = math.log(1.012 + 0.002 * index)
        aspect_log = 0.012 if index % 2 == 0 else -0.012
        params[f"cadio_size_{profile_id}"] = size_log
        params[f"cadio_aspect_{profile_id}"] = aspect_log
        expected_scales[profile_id] = (
            math.exp(size_log + aspect_log),
            math.exp(size_log - aspect_log),
        )

    shifts: dict[int, tuple[float, float]] = {}
    for index, feature in enumerate(features):
        du = 0.12 + 0.025 * index
        dv = -0.10 - 0.02 * index
        params[f"cadio_shift_u_{feature.index}"] = du
        params[f"cadio_shift_v_{feature.index}"] = dv
        shifts[feature.index] = (du, dv)
    return params, {**expected_scales, **{-(k + 1): v for k, v in shifts.items()}}


def zero_parameters(features) -> dict[str, float]:
    params: dict[str, float] = {}
    profile_ids = {
        feature.profile_ids[id(call)]
        for feature in features
        for call in feature.profile_calls
    }
    for profile_id in profile_ids:
        params[f"cadio_size_{profile_id}"] = 0.0
        params[f"cadio_aspect_{profile_id}"] = 0.0
    for feature in features:
        params[f"cadio_shift_u_{feature.index}"] = 0.0
        params[f"cadio_shift_v_{feature.index}"] = 0.0
    return params


def verify_each_profile_and_tool_independently(
    parameterized: str, features, original, section_axis: str, row_index: int
) -> tuple[int, int]:
    """Change exactly one profile or one cut tool at a time."""
    base = zero_parameters(features)
    profile_ids = sorted({
        feature.profile_ids[id(call)]
        for feature in features
        for call in feature.profile_calls
    })
    checked_profiles = 0
    checked_tools = 0

    for profile_id in profile_ids:
        params = dict(base)
        params[f"cadio_size_{profile_id}"] = math.log(1.02)
        params[f"cadio_aspect_{profile_id}"] = 0.01
        changed = _execute(parameterized, params)
        check_basic_shape(changed, f"row {row_index} independent profile {profile_id}")
        bbox_dev = bbox_error(original, changed)
        if bbox_dev > BBOX_TOLERANCE_MM:
            raise AssertionError(
                f"row {row_index}: changing only profile {profile_id} changed BBox by {bbox_dev:.6g} mm"
            )
        outer_dev, _ = compare_external_contours(original, changed)
        if outer_dev > OUTER_CONTOUR_TOLERANCE_MM:
            raise AssertionError(
                f"row {row_index}: changing only profile {profile_id} altered the external contour by {outer_dev:.6g} mm"
            )
        inner_dev, changed_sections = detect_internal_contour_change(original, changed, section_axis)
        if changed_sections < 1 or inner_dev <= INTERNAL_CHANGE_TOLERANCE_MM:
            raise AssertionError(
                f"row {row_index}: profile {profile_id} did not independently change an internal contour"
            )
        _i, _s, probe_clear = _section_measure(
            changed, section_axis, "Y" if section_axis != "Y" else "X", stations=3, clearance_stations=9
        )
        if probe_clear is None or probe_clear < 2.0 - 1e-5:
            raise AssertionError(f"row {row_index}: profile {profile_id} violates the 2 mm sampled clearance")
        checked_profiles += 1
        log(
            f"  independent profile {profile_id}: size/aspect changed; "
            f"outer deviation={outer_dev:.5g} mm; internal change={inner_dev:.5g} mm"
        )

    for feature in features:
        params = dict(base)
        du = 0.22 + 0.03 * feature.index
        dv = -0.17 - 0.02 * feature.index
        params[f"cadio_shift_u_{feature.index}"] = du
        params[f"cadio_shift_v_{feature.index}"] = dv
        changed = _execute(parameterized, params)
        check_basic_shape(changed, f"row {row_index} independent tool shift {feature.index}")
        bbox_dev = bbox_error(original, changed)
        if bbox_dev > BBOX_TOLERANCE_MM:
            raise AssertionError(
                f"row {row_index}: shifting only tool {feature.index} changed BBox by {bbox_dev:.6g} mm"
            )
        outer_dev, _ = compare_external_contours(original, changed)
        if outer_dev > OUTER_CONTOUR_TOLERANCE_MM:
            raise AssertionError(
                f"row {row_index}: shifting only tool {feature.index} altered the external contour by {outer_dev:.6g} mm"
            )
        inner_dev, changed_sections = detect_internal_contour_change(original, changed, section_axis)
        if changed_sections < 1 or inner_dev <= INTERNAL_CHANGE_TOLERANCE_MM:
            raise AssertionError(
                f"row {row_index}: tool {feature.index} did not independently move an internal contour"
            )
        _i, _s, probe_clear = _section_measure(
            changed, section_axis, "Y" if section_axis != "Y" else "X", stations=3, clearance_stations=9
        )
        if probe_clear is None or probe_clear < 2.0 - 1e-5:
            raise AssertionError(f"row {row_index}: shifting tool {feature.index} violates the 2 mm sampled clearance")
        checked_tools += 1
        log(
            f"  independent tool {feature.index}: shift=({du:.3f}, {dv:.3f}) mm; "
            f"outer deviation={outer_dev:.5g} mm; internal change={inner_dev:.5g} mm"
        )

    return checked_profiles, checked_tools


def test_dataset_row(candidate: dict[str, Any], out_root: Path, steps: int) -> dict[str, Any]:
    row_index = candidate["row_index"]
    code = candidate["code"]
    analysis = candidate["analysis"]
    public_features = analysis["cut_features"]
    features = extract_cut_features(code)
    section_axes = {feature.section_axis for feature in features}
    if len(section_axes) != 1:
        raise AssertionError("после повторного извлечения features обнаружены разные section_axis")
    section_axis = next(iter(section_axes))
    bending_axis = "Y" if section_axis != "Y" else "X"

    log("\n" + "=" * 78)
    log(f"DATASET ROW {row_index} | {candidate.get('source_id')}")
    log(candidate.get("path") or "")
    log(f"Профили: {analysis.get('profile_types')}; cut_features={len(public_features)}")
    log(f"Плоскость: {features[0].plane}; section_axis={section_axis}; bending_axis={bending_axis}")
    log("=" * 78)

    original = _execute(code)
    check_basic_shape(original, f"row {row_index} original")
    initial_volume = float(original.Volume())
    initial_bbox = bbox_tuple(original)

    _initial_i, _initial_sections, initial_clearance = _section_measure(
        original, section_axis, bending_axis, stations=3, clearance_stations=9
    )
    if initial_clearance is None or not math.isfinite(initial_clearance) or initial_clearance < 2.5:
        raise AssertionError(
            f"row {row_index}: исходный sampled clearance должен быть не меньше 2.5 мм "
            f"для проверки ограничения 2.0 мм; получено {initial_clearance}"
        )
    min_wall = 2.0

    # A. Deterministic perturbation proves that the parameterization really
    # changes each profile's two dimensions and moves each cut tool separately.
    parameterized = _parameterize(
        code, features, optimize_positions=True, optimize_sizes=True
    )

    log("\nINDEPENDENCE TESTS: one hole/profile or one cutter is changed at a time")
    independent_profiles, independent_tools = verify_each_profile_and_tool_independently(
        parameterized, features, original, section_axis, row_index
    )
    if independent_profiles < 2 or independent_tools < 2:
        raise AssertionError(
            f"row {row_index}: не подтверждена независимость минимум двух профилей и двух инструментов"
        )

    params, probe_meta = make_probe_parameters(features)
    probe = _execute(parameterized, params)
    check_basic_shape(probe, f"row {row_index} forced parameter probe")

    forced_bbox_error = max(abs(x - y) for x, y in zip(initial_bbox, bbox_tuple(probe)))
    if forced_bbox_error > BBOX_TOLERANCE_MM:
        raise AssertionError(
            f"row {row_index}: принудительное изменение параметров изменило BBox "
            f"на {forced_bbox_error:.6g} мм"
        )

    outer_error, checked_sections = compare_external_contours(original, probe)
    if outer_error > OUTER_CONTOUR_TOLERANCE_MM:
        raise AssertionError(
            f"row {row_index}: внешние контуры изменились; "
            f"max sampled Hausdorff={outer_error:.6g} мм"
        )

    internal_change, changed_sections = detect_internal_contour_change(
        original, probe, section_axis
    )
    if changed_sections < 1 or internal_change <= INTERNAL_CHANGE_TOLERANCE_MM:
        raise AssertionError(
            f"row {row_index}: принудительное изменение размеров/положения "
            "не проявилось на внутренних контурах сечений"
        )

    probe_volume = float(probe.Volume())
    volume_change = 100.0 * (probe_volume / initial_volume - 1.0)
    if abs(volume_change) > 5.0:
        raise AssertionError(
            f"row {row_index}: controlled probe changed volume by {volume_change:.4f}% (>5%)"
        )

    _probe_i, _probe_sections, probe_clearance = _section_measure(
        probe, section_axis, bending_axis, stations=3, clearance_stations=9
    )
    if probe_clearance is None or probe_clearance < min_wall - 1e-5:
        raise AssertionError(
            f"row {row_index}: controlled probe нарушил тестовый sampled clearance "
            f"{min_wall:.4g} мм; получено {probe_clearance}"
        )

    log("FORCED PARAMETER PROBE: OK")
    log(f"  independently checked profiles: {independent_profiles}")
    log(f"  independently checked tools: {independent_tools}")
    log(f"  BBox deviation: {forced_bbox_error:.8g} mm")
    log(f"  sampled outer contour Hausdorff max: {outer_error:.8g} mm")
    log(f"  outer sections compared: {checked_sections}")
    log(f"  internal contour change max: {internal_change:.8g} mm")
    log(f"  sections with internal change: {changed_sections}")
    log(f"  volume change: {volume_change:.6f}%")
    log(f"  sampled clearance (required >= 2.0 mm): {initial_clearance:.5g} -> {probe_clearance:.5g} mm")
    log("  Profile scales:")
    for key, value in sorted(probe_meta.items()):
        if key >= 0:
            log(f"    profile {key}: scale_u={value[0]:.6f}, scale_v={value[1]:.6f}")
    log("  Independent per-tool shifts:")
    for feature_id, (du, dv) in sorted({k: v for k, v in probe_meta.items() if k < 0}.items()):
        log(f"    feature {-feature_id - 1}: du={du:.4f} mm, dv={dv:.4f} mm")

    # B. Run the actual optimizer against this real dataset source.
    row_dir = out_root / f"row_{row_index}"
    report = optimize_cut_features(
        code,
        row_dir,
        bending_axis=bending_axis,
        section_axis=section_axis,
        min_wall_mm=min_wall,
        optimize_positions=True,
        steps=steps,
        max_aspect_ratio=1.2,
        objective_stations=3,
        clearance_stations=9,
        seed=42,
        require_single_solid=True,
        restarts=1,
        optimize_sizes=True,
        max_size_scale=1.08,
        max_volume_change_percent=5.0,
    )

    best_source = (row_dir / "best.py").read_text(encoding="utf-8")
    best_shape = _execute(best_source)
    check_basic_shape(best_shape, f"row {row_index} optimized")

    bbox_dev = max(abs(x - y) for x, y in zip(initial_bbox, bbox_tuple(best_shape)))
    if bbox_dev > BBOX_TOLERANCE_MM:
        raise AssertionError(f"row {row_index}: optimized BBox changed by {bbox_dev:.6g} mm")

    best_outer_error, best_checked_sections = compare_external_contours(original, best_shape)
    if best_outer_error > OUTER_CONTOUR_TOLERANCE_MM:
        raise AssertionError(
            f"row {row_index}: optimized external contours changed; "
            f"max sampled Hausdorff={best_outer_error:.6g} mm"
        )

    if not report.get("minimum_clearance_satisfied"):
        raise AssertionError(f"row {row_index}: optimize_cut_features reports clearance violation")
    if not report.get("valid_brep") or report.get("solid_count") != 1:
        raise AssertionError(f"row {row_index}: optimizer result failed B-Rep/solid validation")
    if abs(float(report.get("volume_change_percent", 1e9))) > 5.0 + 1e-4:
        raise AssertionError(f"row {row_index}: optimizer volume tolerance exceeded")

    profile_rows = report.get("optimized", {}).get("profile_parameters", [])
    shift_rows = report.get("optimized", {}).get("cut_tool_positions", [])
    changed_profiles = sum(
        abs(float(item.get("scale_u", 1.0)) - 1.0) > 1e-4
        or abs(float(item.get("scale_v", 1.0)) - 1.0) > 1e-4
        for item in profile_rows
    )
    moved_tools = sum(
        abs(float(item.get("shift_u_mm", 0.0))) > 1e-3
        or abs(float(item.get("shift_v_mm", 0.0))) > 1e-3
        for item in shift_rows
    )

    log("ACTUAL OPTIMIZER: OK")
    log(f"  objective improvement: {report.get('relative_improvement_percent')} %")
    log(f"  volume change: {report.get('volume_change_percent')} %")
    log(f"  bbox deviation: {bbox_dev:.8g} mm")
    log(f"  sampled external contour Hausdorff max: {best_outer_error:.8g} mm")
    log(f"  external sections compared: {best_checked_sections}")
    log(f"  profiles with changed size/shape: {changed_profiles}/{len(profile_rows)}")
    log(f"  tools with nonzero optimizer shift: {moved_tools}/{len(shift_rows)}")
    log(f"  optimizer evaluations: {report.get('optimizer', {}).get('function_evaluations')}")
    log(f"  artifacts: {row_dir}")
    if changed_profiles == 0 or moved_tools == 0:
        log("  NOTE: optimizer selected baseline/zero movement for one parameter family; the controlled probe above independently verified that the CADio parameterization can change it.")

    (row_dir / "dataset_test_summary.json").write_text(
        json.dumps({
            "dataset": DATASET,
            "row_index": row_index,
            "source_id": candidate.get("source_id"),
            "path": candidate.get("path"),
            "tags": candidate.get("tags"),
            "forced_probe": {
                "independently_checked_profiles": independent_profiles,
                "independently_checked_tools": independent_tools,
                "bbox_deviation_mm": forced_bbox_error,
                "outer_contour_hausdorff_max_mm": outer_error,
                "outer_sections_compared": checked_sections,
                "internal_contour_change_max_mm": internal_change,
                "internal_changed_sections": changed_sections,
                "volume_change_percent": volume_change,
                "initial_clearance_mm": initial_clearance,
                "probe_clearance_mm": probe_clearance,
                "profile_scales": {str(k): list(v) for k, v in probe_meta.items() if k >= 0},
                "per_tool_shifts_mm": {str(-k - 1): list(v) for k, v in probe_meta.items() if k < 0},
            },
            "optimizer": {
                "relative_improvement_percent": report.get("relative_improvement_percent"),
                "volume_change_percent": report.get("volume_change_percent"),
                "bbox_deviation_mm": bbox_dev,
                "outer_contour_hausdorff_max_mm": best_outer_error,
                "changed_profiles": changed_profiles,
                "profile_count": len(profile_rows),
                "moved_tools": moved_tools,
                "tool_count": len(shift_rows),
                "function_evaluations": report.get("optimizer", {}).get("function_evaluations"),
            },
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    return {
        "row_index": row_index,
        "source_id": candidate.get("source_id"),
        "forced_probe_ok": True,
        "optimizer_ok": True,
        "changed_profiles": changed_profiles,
        "moved_tools": moved_tools,
        "artifacts": str(row_dir),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-row", type=int, default=0)
    parser.add_argument("--scan-rows", type=int, default=10000)
    parser.add_argument("--page-size", type=int, default=100)
    parser.add_argument("--target", type=int, default=3)
    parser.add_argument("--steps", type=int, default=12)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    if args.start_row < 0 or args.scan_rows < 1 or args.target < 1:
        parser.error("start-row >= 0; scan-rows >= 1; target >= 1")
    if not 1 <= args.page_size <= 100:
        parser.error("page-size must be between 1 and 100")

    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_root = args.output or (Path("test_reports") / f"cadevolve_priority_{stamp}")
    out_root.mkdir(parents=True, exist_ok=True)

    log("=" * 78)
    log("CADio — CADEvolve dataset-driven priority geometry test")
    log(f"Dataset: {DATASET} | config=default | split=train")
    log("Priority: independently change profile dimensions + per-cut shifts, while preserving sampled external contours")
    log(f"Scan: rows {args.start_row}..{args.start_row + args.scan_rows - 1}; target={args.target}; steps={args.steps}")
    log("=" * 78)

    candidates: list[dict[str, Any]] = []
    scan_end = args.start_row + args.scan_rows
    static_supported = 0
    rows_seen = 0
    rejected_reasons: dict[str, int] = {}

    for offset in range(args.start_row, scan_end, args.page_size):
        length = min(args.page_size, scan_end - offset)
        try:
            batch = get_dataset_rows(offset, length)
        except Exception as exc:
            raise RuntimeError(f"Не удалось загрузить CADEvolve rows offset={offset}: {type(exc).__name__}: {exc}") from exc
        rows_seen += len(batch)
        for row_index in sorted(batch):
            item = batch[row_index]
            row = item["row"]
            code = item["code"]
            ok, reason, analysis = is_dataset_candidate(code)
            if not ok:
                key = reason[:110]
                rejected_reasons[key] = rejected_reasons.get(key, 0) + 1
                continue
            static_supported += 1
            candidates.append({
                "row_index": row_index,
                "source_id": row.get("source_id"),
                "path": row.get("normalized_archive_member_path"),
                "tags": row.get("source_feature_tags") or [],
                "code": code,
                "analysis": analysis,
            })
            log(
                f"[STATIC CANDIDATE] row={row_index} source_id={row.get('source_id')} "
                f"profiles={analysis.get('profile_types')}"
            )
            if len(candidates) >= args.target:
                break
        log(f"Scanned through row {offset + length - 1}; received={rows_seen}; candidates={len(candidates)}")
        if len(candidates) >= args.target:
            break

    log("\nSTATIC DATASET SCAN SUMMARY")
    log(f"  rows received: {rows_seen}")
    log(f"  static eligible candidates: {static_supported}")
    log(f"  requested real models: {args.target}")
    log(f"  actual candidates: {len(candidates)}")
    log("  frequent skip reasons:")
    for reason, count in sorted(rejected_reasons.items(), key=lambda kv: kv[1], reverse=True)[:12]:
        log(f"    {count:5d} x {reason}")

    if not candidates:
        log("\nNO SUITABLE DATASET ROW FOUND IN THE SCANNED RANGE.")
        log("Increase --scan-rows, for example to 50000. No model code was executed.")
        return 2

    log("\nCANDIDATE ROWS (real CADEvolve code; next step executes them locally):")
    for item in candidates:
        log(f"  row={item['row_index']} | {item.get('source_id')} | {item.get('path')}")
        log(f"    https://huggingface.co/datasets/{DATASET}/viewer?row={item['row_index']}")

    log("\nSECURITY NOTICE: these are Python programs from a public dataset.")
    log("validate_source() is only a static preflight, NOT a sandbox.")
    log("The selected CadQuery source will run locally after explicit consent.")
    answer = input("Type EXECUTE to run these real dataset models, or anything else to stop: ").strip()
    if answer != "EXECUTE":
        log("Stopped before executing dataset code. Static scan only.")
        return 3

    results = []
    failures = []
    for candidate in candidates:
        try:
            results.append(test_dataset_row(candidate, out_root, args.steps))
        except Exception as exc:
            failures.append({
                "row_index": candidate["row_index"],
                "source_id": candidate.get("source_id"),
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(),
            })
            log(f"\n[FAILED row {candidate['row_index']}] {type(exc).__name__}: {exc}")
            log(traceback.format_exc())

    summary = {
        "dataset": DATASET,
        "scan": {"start_row": args.start_row, "scan_rows": args.scan_rows, "rows_received": rows_seen},
        "target_models": args.target,
        "selected_models": [
            {"row_index": x["row_index"], "source_id": x.get("source_id"), "path": x.get("path")}
            for x in candidates
        ],
        "passed": results,
        "failures": failures,
    }
    (out_root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    log("\n" + "=" * 78)
    log("FINAL DATASET GEOMETRY TEST SUMMARY")
    log(f"  passed: {len(results)}")
    log(f"  failed: {len(failures)}")
    log(f"  output: {out_root.resolve()}")
    log("=" * 78)
    if failures:
        for failure in failures:
            log(f"FAILED row={failure['row_index']}: {failure['error']}")
        return 1
    if len(results) < args.target:
        log("NOTE: fewer eligible models were found than requested; increase --scan-rows for broader coverage.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

'@

[System.IO.File]::WriteAllText($TestFile, $PythonTest, [System.Text.UTF8Encoding]::new($false))

Write-Host ''
Write-Host 'CADio — приоритетный тест НАСТОЯЩИХ моделей CADEvolve' -ForegroundColor Cyan
Write-Host 'Сканируются строки датасета; затем будет отдельное подтверждение исполнения найденного CadQuery-кода.' -ForegroundColor Yellow
Write-Host ''

& $Python $TestFile --start-row 0 --scan-rows 10000 --page-size 100 --target 3 --steps 12
$Code = $LASTEXITCODE
Remove-Item $TestFile -Force -ErrorAction SilentlyContinue
if ($Code -ne 0) {
    Write-Host "Тест завершён с кодом $Code" -ForegroundColor Red
    exit $Code
}
Write-Host 'Тест CADEvolve завершён успешно.' -ForegroundColor Green
