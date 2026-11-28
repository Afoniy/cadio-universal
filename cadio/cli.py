from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import sys
import time

from .beam import generate_demo_cases, load_case, optimize_case, exact_section_properties, _validate_brep, _cad_inertia
from .extract import inspect_source
from .task import interpret_prompt


def command_generate(args) -> int:
    paths = generate_demo_cases(args.out, args.count, args.seed)
    print(json.dumps({"created": [str(p) for p in paths]}, ensure_ascii=False, indent=2))
    return 0


def command_evaluate(args) -> int:
    case_path = Path(args.case)
    case = load_case(case_path)
    props = exact_section_properties(case)
    code = (case_path.parent / "initial.py").read_text(encoding="utf-8")
    result = {"case": case.to_dict(), "exact_section": props}
    if args.check_cad:
        brep = _validate_brep(case, code, props["material_volume_mm3"])
        result["cad"] = {k: v for k, v in brep.items() if k != "shape"}
        result["cad"]["Ix_mm4"] = _cad_inertia(brep["shape"], "X")
    if args.check_parser:
        result["parser"] = inspect_source(code)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def command_optimize(args) -> int:
    case = load_case(args.case)
    out = Path(args.out)
    report = optimize_case(case, out, steps=args.steps, objective_mode=args.objective,
                           optimize_offsets=args.optimize_offsets, min_wall_mm=args.min_wall,
                           seed=args.seed, bending_axis=args.axis, optimizer_method=args.method)
    print(json.dumps({k: report[k] for k in ("initial", "optimized", "relative_improvement_percent",
                                             "volume_change_percent", "wall_constraints_satisfied",
                                             "optimizer", "outputs")}, ensure_ascii=False, indent=2))
    return 0


def command_benchmark(args) -> int:
    base = Path(args.data)
    cases = sorted(base.glob("*/case.json"))
    if not cases:
        raise SystemExit(f"В {base} не найдены */case.json")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for case_file in cases:
        case = load_case(case_file)
        started = time.perf_counter()
        result = optimize_case(case, out / case.case_id, steps=args.steps,
                               objective_mode=args.objective, seed=args.seed, optimizer_method=args.method)
        runtime = time.perf_counter() - started
        reference_file = case_file.parent / "reference.json"
        reference = json.loads(reference_file.read_text(encoding="utf-8")) if reference_file.exists() else {}
        achieved = result["optimized"]["objective_exact_mm4"]
        ref = float(reference.get("Ix_mm4", achieved))
        proven = bool(reference.get("reference_is_proven_optimum", False))
        comparison = (achieved / max(abs(ref), 1.0) - 1.0) * 100.0
        proven_gap = max(0.0, -comparison) if proven else None
        rows.append({"case_id": case.case_id, "initial_Ix_mm4": result["initial"]["objective_exact_mm4"],
                     "optimized_Ix_mm4": achieved, "reference_Ix_mm4": ref,
                     "reference_is_proven_optimum": proven,
                     "gap_to_proven_optimum_percent": proven_gap,
                     "comparison_vs_reference_percent": comparison,
                     "improvement_percent": result["relative_improvement_percent"],
                     "wall_ok": result["wall_constraints_satisfied"], "brep_valid": result["valid_brep"],
                     "runtime_seconds": runtime, "evaluations": result["optimizer"]["function_evaluations"]})
    with (out / "results.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader(); writer.writerows(rows)
    (out / "summary.json").write_text(json.dumps({"case_count": len(rows), "results": rows,
        "all_brep_valid": all(r["brep_valid"] for r in rows), "all_walls_ok": all(r["wall_ok"] for r in rows)},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"case_count": len(rows), "all_brep_valid": all(r["brep_valid"] for r in rows),
                      "all_walls_ok": all(r["wall_ok"] for r in rows), "results_csv": str(out / "results.csv")},
                     ensure_ascii=False, indent=2))
    return 0


def command_inspect_source(args) -> int:
    code = Path(args.source).read_text(encoding="utf-8-sig")
    report = inspect_source(code)
    if args.prompt:
        report["task"] = interpret_prompt(args.prompt).to_dict()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["parse_ok"] else 2



def command_inspect_cad(args) -> int:
    from .universal import inspect_cut_features
    source = Path(args.source).read_text(encoding="utf-8-sig")
    report = inspect_cut_features(source)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("parse_ok") else 2


def command_optimize_cad(args) -> int:
    from .universal import optimize_cut_features
    source = Path(args.source).read_text(encoding="utf-8-sig")
    report = optimize_cut_features(
        source, args.out, bending_axis=args.axis, section_axis=args.section_axis,
        min_wall_mm=args.min_wall, optimize_positions=args.optimize_positions,
        steps=args.steps, max_aspect_ratio=args.max_axis_scale,
        objective_stations=args.stations, clearance_stations=args.clearance_stations,
        optimize_sizes=args.optimize_sizes, max_size_scale=args.max_size_scale,
        max_volume_change_percent=args.max_volume_change_percent,
        seed=args.seed, restarts=args.restarts,
        require_single_solid=not args.allow_multiple_solids,
    )
    summary = {
        "relative_improvement_percent": report["relative_improvement_percent"],
        "volume_change_percent": report["volume_change_percent"],
        "valid_brep": report["valid_brep"],
        "solid_count": report["solid_count"],
        "minimum_clearance_satisfied": report["minimum_clearance_satisfied"],
        "outputs": report["outputs"],
        "settings": report["settings"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cadio", description="CADio — semantic constrained optimization for supported CadQuery cut-feature families")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("generate", help="Создать демонстрационные CADio cases")
    p.add_argument("--out", required=True); p.add_argument("--count", type=int, default=9); p.add_argument("--seed", type=int, default=42)
    p.set_defaults(func=command_generate)
    p = sub.add_parser("evaluate", help="Проверить точные свойства, CAD B-Rep и AST-парсер")
    p.add_argument("case"); p.add_argument("--check-cad", action="store_true"); p.add_argument("--check-parser", action="store_true")
    p.set_defaults(func=command_evaluate)
    p = sub.add_parser("optimize", help="Оптимизировать параметрическое сечение балки")
    p.add_argument("case"); p.add_argument("--out", required=True); p.add_argument("--steps", type=int, default=200)
    p.add_argument("--objective", choices=["exact", "cad"], default="exact"); p.add_argument("--optimize-offsets", action="store_true")
    p.add_argument("--min-wall", type=float, default=None); p.add_argument("--seed", type=int, default=42)
    p.add_argument("--axis", choices=["X", "Y"], default="X")
    p.add_argument("--method", choices=["SLSQP", "ProjectedAdam"], default="SLSQP")
    p.set_defaults(func=command_optimize)
    p = sub.add_parser("benchmark", help="Сравнить оптимизацию на каталоге demo cases")
    p.add_argument("data"); p.add_argument("--out", required=True); p.add_argument("--steps", type=int, default=200)
    p.add_argument("--objective", choices=["exact", "cad"], default="exact"); p.add_argument("--seed", type=int, default=42)
    p.add_argument("--method", choices=["SLSQP", "ProjectedAdam"], default="SLSQP")
    p.set_defaults(func=command_benchmark)
    p = sub.add_parser("inspect-source", help="AST-анализ прямоугольных beam cases")
    p.add_argument("source"); p.add_argument("--prompt", default="")
    p.set_defaults(func=command_inspect_source)
    p = sub.add_parser("inspect-cad", help="Статический анализ универсальных CadQuery cut-профилей без исполнения кода")
    p.add_argument("source")
    p.set_defaults(func=command_inspect_cad)
    p = sub.add_parser("optimize-cad", help="Оптимизировать распознанные 2D cut-профили на реальном CadQuery B-Rep")
    p.add_argument("source"); p.add_argument("--out", required=True)
    p.add_argument("--axis", choices=["X", "Y", "Z"], default="X", help="Ось изгиба")
    p.add_argument("--section-axis", choices=["X", "Y", "Z"], default=None)
    p.add_argument("--min-wall", type=float, default=2.0)
    p.add_argument("--steps", type=int, default=80)
    p.add_argument("--max-axis-scale", type=float, default=2.0)
    p.add_argument("--stations", type=int, default=5)
    p.add_argument("--clearance-stations", type=int, default=21)
    p.add_argument("--optimize-sizes", action="store_true", help="Разрешить общий масштаб размера каждого распознанного профиля")
    p.add_argument("--max-size-scale", type=float, default=1.5)
    p.add_argument("--max-volume-change-percent", type=float, default=5.0)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--restarts", type=int, default=3, choices=range(1, 11))
    p.add_argument("--optimize-positions", action="store_true")
    p.add_argument("--allow-multiple-solids", action="store_true")
    p.set_defaults(func=command_optimize_cad)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
