from __future__ import annotations

import csv
import json
import math
import random
import time
import uuid
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import minimize

from .extract import RectangularBeamModel, RectVoid, extract_rectangular_beam
from .task import OptimizationTask
from .baseline import projected_adam


@dataclass
class BeamCase:
    case_id: str
    outer_width_mm: float
    outer_height_mm: float
    length_mm: float
    min_wall_mm: float
    cavities: list[dict[str, float]]
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def exact_section_properties(case: BeamCase, widths: list[float] | None = None,
                             y_offsets: list[float] | None = None) -> dict[str, float]:
    """Exact composite-section centroid and Ix/Iy for rectangular voids."""
    B, H = case.outer_width_mm, case.outer_height_mm
    widths = widths or [c["initial_width_mm"] for c in case.cavities]
    y_offsets = y_offsets or [c.get("center_y_mm", 0.0) for c in case.cavities]
    areas = [float(c["area_mm2"]) for c in case.cavities]
    xs = [float(c.get("center_x_mm", 0.0)) for c in case.cavities]
    hs = [a / w for a, w in zip(areas, widths)]
    A0 = B * H
    A = A0 - sum(areas)
    if A <= 0:
        raise ValueError("Суммарная площадь полостей должна быть меньше площади внешнего сечения.")
    xbar = -sum(a * x for a, x in zip(areas, xs)) / A
    ybar = -sum(a * y for a, y in zip(areas, y_offsets)) / A
    Ix0 = B * H**3 / 12.0 + A0 * ybar**2
    Iy0 = H * B**3 / 12.0 + A0 * xbar**2
    for a, w, h, x, y in zip(areas, widths, hs, xs, y_offsets):
        Ix0 -= w * h**3 / 12.0 + a * (y - ybar)**2
        Iy0 -= h * w**3 / 12.0 + a * (x - xbar)**2
    return {
        "area_mm2": A,
        "centroid_x_mm": xbar,
        "centroid_y_mm": ybar,
        "Ix_mm4": Ix0,
        "Iy_mm4": Iy0,
        "material_volume_mm3": A * case.length_mm,
    }


def _clearance_values(case: BeamCase, widths: list[float], y_offsets: list[float], min_wall: float) -> list[float]:
    B, H = case.outer_width_mm, case.outer_height_mm
    values: list[float] = []
    dims = []
    for cavity, width, cy in zip(case.cavities, widths, y_offsets):
        height = float(cavity["area_mm2"]) / width
        cx = float(cavity.get("center_x_mm", 0.0))
        values.extend([
            B / 2 - abs(cx) - width / 2 - min_wall,
            H / 2 - abs(cy) - height / 2 - min_wall,
        ])
        dims.append((cx, cy, width, height))
    for i in range(len(dims)):
        for j in range(i + 1, len(dims)):
            x1, y1, w1, h1 = dims[i]
            x2, y2, w2, h2 = dims[j]
            gap_x = max(abs(x1 - x2) - (w1 + w2) / 2, 0.0)
            gap_y = max(abs(y1 - y2) - (h1 + h2) / 2, 0.0)
            values.append(math.hypot(gap_x, gap_y) - min_wall)
    return values


def _cadquery_shape(code: str):
    import cadquery as cq
    namespace = {"cq": cq, "math": math}
    # The caller must have received explicit confirmation. This is not a sandbox.
    exec(compile(code, "<cadio-model>", "exec"), namespace, namespace)
    obj = next((namespace[k] for k in ("result", "part", "model") if namespace.get(k) is not None), None)
    if obj is None:
        raise ValueError("В коде не найдена итоговая переменная result, part или model.")
    if isinstance(obj, cq.Workplane):
        vals = obj.vals()
        if len(vals) != 1:
            raise ValueError(f"Workplane содержит {len(vals)} объектов вместо одного.")
        obj = vals[0]
    if not isinstance(obj, cq.Shape):
        raise ValueError("Итоговый объект не является CadQuery Shape.")
    if not obj.isValid():
        raise ValueError("CadQuery построил невалидную B-Rep геометрию.")
    if len(obj.Solids()) != 1:
        raise ValueError(f"Требуется одно твёрдое тело; получено {len(obj.Solids())}.")
    return obj


def _cad_inertia(shape, axis: str = "X") -> float:
    """Measure the selected centroidal area moment from the actual B-Rep section."""
    import cadquery as cq
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp

    bb = shape.BoundingBox()
    zmid = (bb.zmin + bb.zmax) / 2.0
    plane = cq.Plane(origin=(0.0, 0.0, zmid), normal=(0.0, 0.0, 1.0))
    section = cq.Workplane(plane).add(shape).section()
    wires = section.wires().vals()
    if len(wires) < 2:
        raise ValueError("Сечение CAD-модели не содержит внешнего контура и внутренних полостей.")
    wire_areas = [(w, abs(float(cq.Face.makeFromWires(w).Area()))) for w in wires]
    wire_areas.sort(key=lambda item: item[1], reverse=True)
    outer = wire_areas[0][0]
    inners = [item[0] for item in wire_areas[1:]]
    face = cq.Face.makeFromWires(outer, inners)
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face.wrapped, props)
    matrix = props.MatrixOfInertia()
    index = {"X": 1, "Y": 2}.get(axis.upper())
    if index is None:
        raise ValueError("Поддерживаются только оси X и Y в плоскости поперечного сечения.")
    value = float(matrix.Value(index, index))
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"OpenCascade вернул некорректный I{axis.upper()}.")
    return value


def _model_code(case: BeamCase, widths: list[float] | None = None,
                y_offsets: list[float] | None = None) -> str:
    widths = widths or [c["initial_width_mm"] for c in case.cavities]
    y_offsets = y_offsets or [c.get("center_y_mm", 0.0) for c in case.cavities]
    lines = [
        "import cadquery as cq",
        f"B = {case.outer_width_mm:.12g}",
        f"H = {case.outer_height_mm:.12g}",
        f"L = {case.length_mm:.12g}",
        "part = cq.Workplane('XY').box(B, H, L)",
    ]
    for i, (cavity, width, cy) in enumerate(zip(case.cavities, widths, y_offsets)):
        height = float(cavity["area_mm2"]) / width
        cx = float(cavity.get("center_x_mm", 0.0))
        lines.extend([
            f"hole_{i} = (cq.Workplane('XY').center({cx:.12g}, {cy:.12g})"
            f".rect({width:.12g}, {height:.12g}).extrude(L + 2, both=True))",
            f"part = part.cut(hole_{i})",
        ])
    lines.append("result = part")
    return "\n".join(lines) + "\n"


def _validate_brep(case: BeamCase, code: str, expected_volume: float | None = None) -> dict[str, Any]:
    shape = _cadquery_shape(code)
    bb = shape.BoundingBox()
    dims = [float(bb.xlen), float(bb.ylen), float(bb.zlen)]
    expected_dims = [case.outer_width_mm, case.outer_height_mm, case.length_mm]
    if any(abs(a - b) > 1e-5 for a, b in zip(dims, expected_dims)):
        raise ValueError(f"Изменились внешние габариты: фактически {dims}, ожидались {expected_dims}.")
    # This CADio family uses a centered outer box. Checking only lengths would
    # allow a translated source model to be silently recentered on regeneration.
    expected_extents = [(-case.outer_width_mm / 2, case.outer_width_mm / 2),
                        (-case.outer_height_mm / 2, case.outer_height_mm / 2),
                        (-case.length_mm / 2, case.length_mm / 2)]
    actual_extents = [(float(bb.xmin), float(bb.xmax)),
                      (float(bb.ymin), float(bb.ymax)),
                      (float(bb.zmin), float(bb.zmax))]
    if any(abs(a - b) > 1e-5 for pair_a, pair_b in zip(actual_extents, expected_extents)
           for a, b in zip(pair_a, pair_b)):
        raise ValueError(f"Положение внешнего тела относительно начала координат не соответствует контракту: {actual_extents}.")
    volume = float(shape.Volume())
    if expected_volume is not None and abs(volume - expected_volume) > max(1e-5, expected_volume * 1e-7):
        raise ValueError(f"Объём изменился: {volume:.8f} против {expected_volume:.8f} мм³.")
    return {"shape": shape, "valid": bool(shape.isValid()), "solids": len(shape.Solids()),
            "volume_mm3": volume, "bounds_mm": dims, "faces": len(shape.Faces()),
            "edges": len(shape.Edges()), "vertices": len(shape.Vertices())}


def optimize_case(case: BeamCase, out_dir: str | Path, *, steps: int = 200,
                  objective_mode: str = "exact", optimize_offsets: bool = False,
                  min_wall_mm: float | None = None, seed: int = 42,
                  bending_axis: str = "X", optimizer_method: str = "SLSQP") -> dict[str, Any]:
    """Optimize rectangular cavity widths while preserving each cavity area."""
    if objective_mode not in {"exact", "cad"}:
        raise ValueError("objective_mode должен быть exact или cad.")
    if bending_axis.upper() not in {"X", "Y"}:
        raise ValueError("bending_axis должен быть X или Y.")
    bending_axis = bending_axis.upper()
    if optimizer_method not in {"SLSQP", "ProjectedAdam"}:
        raise ValueError("optimizer_method должен быть SLSQP или ProjectedAdam.")
    if steps < 1:
        raise ValueError("steps должен быть положительным целым числом.")
    t = float(min_wall_mm if min_wall_mm is not None else case.min_wall_mm)
    areas = [float(c["area_mm2"]) for c in case.cavities]
    x_centers = [float(c.get("center_x_mm", 0.0)) for c in case.cavities]
    y0 = [float(c.get("center_y_mm", 0.0)) for c in case.cavities]
    w0 = [float(c["initial_width_mm"]) for c in case.cavities]
    initial_clearance = _clearance_values(case, w0, y0, t)
    if min(initial_clearance) < -1e-6:
        raise ValueError(f"Исходная модель нарушает толщину стенки/зазоры: {min(initial_clearance):.6g} мм.")

    bounds: list[tuple[float, float]] = []
    for cavity, cx, cy in zip(case.cavities, x_centers, y0):
        area = float(cavity["area_mm2"])
        max_h = case.outer_height_mm - 2 * (t + abs(cy))
        max_w = case.outer_width_mm - 2 * (t + abs(cx))
        if max_h <= 0 or max_w <= 0:
            raise ValueError("Полость не помещается при заданной минимальной толщине стенки.")
        low = max(area / max_h, 1e-6)
        high = max_w
        if low > high:
            raise ValueError("Площадь полости несовместима с габаритами и минимальной толщиной стенки.")
        bounds.append((low, high))

    n = len(areas)
    if optimize_offsets:
        for _ in range(n):
            bounds.append((-case.outer_height_mm / 2 + t, case.outer_height_mm / 2 - t))
        x_init = np.array(w0 + y0, dtype=float)
    else:
        x_init = np.array(w0, dtype=float)

    def decode(x: np.ndarray) -> tuple[list[float], list[float]]:
        widths = [float(v) for v in x[:n]]
        ys = [float(v) for v in x[n:]] if optimize_offsets else list(y0)
        return widths, ys

    def exact_value(widths: list[float], ys: list[float]) -> float:
        props = exact_section_properties(case, widths, ys)
        return float(props["Ix_mm4"] if bending_axis == "X" else props["Iy_mm4"])

    initial_props = exact_section_properties(case, w0, y0)
    initial_objective = exact_value(w0, y0)
    initial_volume_expected = float(initial_props["material_volume_mm3"])
    initial_brep = _validate_brep(case, _model_code(case, w0, y0), initial_volume_expected)
    cad_objective_initial = _cad_inertia(initial_brep["shape"], bending_axis)

    evaluations = 0
    history: list[dict[str, Any]] = []

    def constraints(x: np.ndarray) -> np.ndarray:
        widths, ys = decode(x)
        return np.asarray(_clearance_values(case, widths, ys, t), dtype=float)

    def objective(x: np.ndarray) -> float:
        nonlocal evaluations
        evaluations += 1
        widths, ys = decode(x)
        violation = constraints(x)
        if len(violation) and float(np.min(violation)) < -1e-7:
            penalty = float(np.sum(np.minimum(violation, 0.0) ** 2))
            value = exact_value(widths, ys)
            return -value / max(abs(initial_objective), 1.0) + 1e4 * penalty
        if objective_mode == "cad":
            candidate_code = _model_code(case, widths, ys)
            try:
                cad = _validate_brep(case, candidate_code, initial_volume_expected)
                value = _cad_inertia(cad["shape"], bending_axis)
            except Exception:
                return 1e6
        else:
            value = exact_value(widths, ys)
        history.append({"evaluation": evaluations, "widths_mm": widths, "y_offsets_mm": ys,
                        "objective_axis": bending_axis, "objective_inertia_mm4": value, "minimum_clearance_mm": float(np.min(violation)) if len(violation) else None})
        return -value / max(abs(initial_objective), 1.0)

    if optimizer_method == "SLSQP":
        result = minimize(
            objective,
            x_init,
            method="SLSQP",
            bounds=bounds,
            constraints=[{"type": "ineq", "fun": constraints}],
            options={"maxiter": int(steps), "ftol": 1e-11, "disp": False},
        )
    else:
        result = projected_adam(
            objective, x_init, bounds, constraints, steps=int(steps),
            learning_rate=0.035, finite_difference_step=1e-4, patience=35,
        )
    best_widths, best_ys = decode(result.x)
    final_clearance = _clearance_values(case, best_widths, best_ys, t)
    if min(final_clearance) < -1e-5:
        raise RuntimeError(f"Оптимизатор вернул недопустимое решение: минимальный зазор {min(final_clearance):.6g} мм.")

    best_code = _model_code(case, best_widths, best_ys)
    final_brep = _validate_brep(case, best_code, initial_volume_expected)
    final_objective_exact = exact_value(best_widths, best_ys)
    final_objective_cad = _cad_inertia(final_brep["shape"], bending_axis)
    if abs(final_objective_cad - final_objective_exact) > max(1.0, abs(final_objective_exact) * 2e-5):
        raise RuntimeError(f"Расхождение exact/CAD Ix слишком велико: {final_objective_exact:.6f} против {final_objective_cad:.6f} мм⁴.")

    output = Path(out_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    initial_code = _model_code(case, w0, y0)
    (output / "initial.py").write_text(initial_code, encoding="utf-8")
    (output / "best.py").write_text(best_code, encoding="utf-8")
    import cadquery as cq
    cq.exporters.export(initial_brep["shape"], str(output / "initial.step"))
    cq.exporters.export(final_brep["shape"], str(output / "best.step"))
    cq.exporters.export(initial_brep["shape"], str(output / "initial.stl"))
    cq.exporters.export(final_brep["shape"], str(output / "best.stl"))
    with (output / "history.csv").open("w", newline="", encoding="utf-8") as f:
        if history:
            writer = csv.DictWriter(f, fieldnames=list(history[0].keys()))
            writer.writeheader()
            writer.writerows(history)

    initial_area = case.outer_width_mm * case.outer_height_mm - sum(areas)
    final_props = exact_section_properties(case, best_widths, best_ys)
    report = {
        "cadio_version": "0.4.1",
        "case": case.to_dict(),
        "settings": {"objective_mode": objective_mode, "bending_axis": bending_axis, "min_wall_mm": t, "optimize_vertical_offsets": optimize_offsets,
                     "max_iterations": steps, "seed": seed, "method": optimizer_method},
        "initial": {"widths_mm": w0, "y_offsets_mm": y0, "objective_exact_mm4": initial_objective,
                    "objective_cad_mm4": cad_objective_initial, "volume_mm3": initial_brep["volume_mm3"],
                    "bounds_mm": initial_brep["bounds_mm"]},
        "optimized": {"widths_mm": best_widths,
                      "heights_mm": [a / w for a, w in zip(areas, best_widths)],
                      "y_offsets_mm": best_ys, "objective_exact_mm4": final_objective_exact,
                      "objective_cad_mm4": final_objective_cad, "volume_mm3": final_brep["volume_mm3"],
                      "bounds_mm": final_brep["bounds_mm"]},
        "relative_improvement_percent": (final_objective_cad / cad_objective_initial - 1) * 100.0,
        "objective_metric": f"I{bending_axis}",
        "volume_change_percent": (final_brep["volume_mm3"] / initial_brep["volume_mm3"] - 1) * 100.0,
        "material_area_preserved": abs(final_props["area_mm2"] - initial_area) < 1e-8,
        "wall_constraints_satisfied": min(final_clearance) >= -1e-6,
        "minimum_wall_or_gap_mm": float(min(final_clearance)),
        "valid_brep": final_brep["valid"],
        "solid_count": final_brep["solids"],
        "optimizer": {"method": optimizer_method, "success": bool(result.success), "status": int(result.status), "message": str(result.message),
                      "iterations": int(getattr(result, "nit", 0)), "function_evaluations": int(evaluations),
                      "native_nfev": int(getattr(result, "nfev", evaluations))},
        "outputs": {name: str((output / name).resolve()) for name in
                    ("initial.py", "best.py", "initial.step", "best.step", "initial.stl", "best.stl", "history.csv")},
    }
    (output / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def optimize_source_rectangular_beam(source: str, task: OptimizationTask, out_dir: str | Path,
                                     *, steps: int = 200, objective_mode: str = "cad",
                                     optimizer_method: str = "SLSQP") -> dict[str, Any]:
    """Optimize eligible rect() through-cavities in a simple centered XY beam."""
    from .extract import extract_rectangular_beam
    model = extract_rectangular_beam(source)
    cavities = [{"area_mm2": v.area_mm2, "initial_width_mm": v.width_mm,
                 "center_x_mm": v.center_x_mm, "center_y_mm": v.center_y_mm} for v in model.voids]
    case = BeamCase("source_model", model.width_mm, model.height_mm, model.length_mm,
                    task.min_wall_mm, cavities, "Semantically extracted from a supported CadQuery source pattern.")
    # Rebuild a canonical model from the extracted semantic parameters. The original
    # source is preserved separately in the result directory for traceability.
    if not task.preserve_material:
        raise ValueError("Текущее семейство CADio оптимизирует при фиксированной площади каждой полости. Задача с изменяемым объёмом пока не поддерживается.")
    # Validate the submitted source itself before building a canonical parametric
    # representation. This catches one-sided cuts, hidden extra volumes and a
    # mismatch between the AST-derived semantic parameters and the actual B-Rep.
    initial_widths = [v.width_mm for v in model.voids]
    initial_y = [v.center_y_mm for v in model.voids]
    expected = exact_section_properties(case, initial_widths, initial_y)
    source_brep = _validate_brep(case, source, expected["material_volume_mm3"])
    source_cad_objective = _cad_inertia(source_brep["shape"], task.bending_axis)
    source_exact_objective = expected["Ix_mm4"] if task.bending_axis == "X" else expected["Iy_mm4"]
    if abs(source_cad_objective - source_exact_objective) > max(1.0, abs(source_exact_objective) * 2e-5):
        raise ValueError("Семантическая карта не совпала с реальным CAD-сечением: exact и B-Rep моменты инерции различаются.")
    report = optimize_case(case, out_dir, steps=steps, objective_mode=objective_mode,
                           optimize_offsets=task.optimize_vertical_offsets,
                           min_wall_mm=task.min_wall_mm, bending_axis=task.bending_axis,
                           optimizer_method=optimizer_method)
    output = Path(out_dir)
    (output / "source_original.py").write_text(source, encoding="utf-8")
    report["source_parameterization"] = "Generated canonical beam CAD from AST-extracted outer box and rect() cut profiles."
    report["original_source_verification"] = {
        "valid_brep": source_brep["valid"], "solid_count": source_brep["solids"],
        "volume_mm3": source_brep["volume_mm3"], "bounds_mm": source_brep["bounds_mm"],
        "objective_exact_mm4": source_exact_objective, "objective_cad_mm4": source_cad_objective,
        "exact_cad_match": True,
    }
    report["task"] = task.to_dict()
    (output / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def make_canonical_case() -> BeamCase:
    return BeamCase(
        case_id="canonical",
        outer_width_mm=40.0,
        outer_height_mm=60.0,
        length_mm=200.0,
        min_wall_mm=2.0,
        cavities=[{"area_mm2": 1800.0, "initial_width_mm": 34.0, "center_x_mm": 0.0, "center_y_mm": 0.0}],
        note="CADio introductory reference: area=1800 mm², optimum 36×50 mm, Ix=345000 mm⁴.",
    )


def generate_demo_cases(out_dir: str | Path, count: int = 9, seed: int = 42) -> list[Path]:
    if count < 1 or count > 100:
        raise ValueError("count должен быть от 1 до 100.")
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    cases = [make_canonical_case()]
    rng = random.Random(seed)
    for i in range(1, count):
        n = 1 + (i % 4)
        B = 60.0
        H = 60.0
        L = 200.0
        t = 2.0
        if n == 1:
            centers = [0.0]
        else:
            spacing = 48.0 / (n - 1)
            centers = [-(spacing * (n - 1) / 2) + j * spacing for j in range(n)]
        cavities = []
        for j, cx in enumerate(centers):
            maxw = min(B - 2 * t - 2 * abs(cx), (spacing - t) if n > 1 else B - 2 * t)
            initial_w = max(6.0, maxw * 0.72)
            h = rng.uniform(7.0, 12.0)
            area = initial_w * h
            cavities.append({"area_mm2": round(area, 6), "initial_width_mm": round(initial_w, 6),
                             "center_x_mm": round(cx, 6), "center_y_mm": 0.0})
        cases.append(BeamCase(f"multi_{i:02d}", B, H, L, t, cavities,
                              "Generated multi-cavity rectangular beam; per-cavity area fixed."))

    created: list[Path] = []
    for case in cases[:count]:
        folder = root / case.case_id
        if folder.exists():
            raise FileExistsError(f"Каталог {folder} уже существует; выбери новый out-каталог.")
        folder.mkdir(parents=True)
        (folder / "case.json").write_text(json.dumps(case.to_dict(), indent=2), encoding="utf-8")
        (folder / "initial.py").write_text(_model_code(case), encoding="utf-8")
        # Oracle is deliberately emitted only as an evaluation artifact.
        if case.case_id == "canonical":
            oracle_width = 36.0
            oracle = _model_code(case, [oracle_width], [0.0])
            oracle_ix = exact_section_properties(case, [oracle_width], [0.0])["Ix_mm4"]
            method = "closed_form_bound: maximize cavity width while maintaining area and 2 mm walls"
            reference_is_proven = True
        else:
            # The benchmark reference is a separate SLSQP run, not an analytical proof.
            reference_case = case
            start = [c["initial_width_mm"] for c in case.cavities]
            bounds = []
            for c in case.cavities:
                bounds.append((c["area_mm2"] / (case.outer_height_mm - 2 * case.min_wall_mm),
                               case.outer_width_mm - 2 * case.min_wall_mm))
            def obj(x):
                ys = [c["center_y_mm"] for c in case.cavities]
                cl = _clearance_values(case, list(x), ys, case.min_wall_mm)
                if min(cl) < 0:
                    return 1e5 + sum(min(v, 0)**2 for v in cl)
                return -exact_section_properties(case, list(x), ys)["Ix_mm4"]
            opt = minimize(obj, np.array(start), method="SLSQP", bounds=bounds,
                           constraints=[{"type": "ineq", "fun": lambda x: np.array(_clearance_values(case, list(x), [c["center_y_mm"] for c in case.cavities], case.min_wall_mm))}],
                           options={"maxiter": 500, "ftol": 1e-12})
            oracle = _model_code(case, list(opt.x))
            oracle_ix = exact_section_properties(case, list(opt.x))["Ix_mm4"]
            method = "bounded_SLSQP_reference (not a proven global analytic optimum)"
            reference_is_proven = False
        (folder / "oracle.py").write_text(oracle, encoding="utf-8")
        (folder / "reference.json").write_text(json.dumps({"Ix_mm4": oracle_ix, "method": method,
            "reference_is_proven_optimum": reference_is_proven,
            "warning": "oracle/reference file is for evaluation only; do not feed to optimizer."}, indent=2), encoding="utf-8")
        created.append(folder)
    return created


def load_case(path: str | Path) -> BeamCase:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return BeamCase(
        case_id=data["case_id"], outer_width_mm=float(data["outer_width_mm"]),
        outer_height_mm=float(data["outer_height_mm"]), length_mm=float(data["length_mm"]),
        min_wall_mm=float(data["min_wall_mm"]), cavities=list(data["cavities"]), note=data.get("note", ""),
    )
