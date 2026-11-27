# -*- coding: utf-8 -*-
"""Autonomous orchestration layer for the Advanced CadQuery optimizer.

The agent is deliberately deterministic: it inspects a trusted CadQuery
script, derives an optimization plan, runs the existing geometry optimizer,
independently audits the output artifacts/report, and writes an agent report.
It does not require an LLM or external API key.

SECURITY: the underlying optimizer executes model source with Python exec().
Only run trusted CadQuery scripts. This is not a sandbox.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cadquery_optimizer_advanced as optimizer_core


AGENT_VERSION = "1.0.0"
MAX_MODEL_BYTES = 5 * 1024 * 1024


@dataclass
class AgentRequest:
    """User-level task and engineering constraints."""

    model_path: str
    output_root: str = "cadquery_agent_runs"
    goal: str = "Максимизировать момент инерции сечения относительно оси X"
    bending_axis: Optional[str] = None
    min_wall_mm: Optional[float] = None
    min_hole_size_mm: float = 2.0
    preserve_area: bool = True
    optimizer: str = "auto"
    steps: int = 200
    restarts: int = 2
    seed: int = 42
    patience: int = 35
    save_stl: bool = True

    def validate(self) -> None:
        if not str(self.model_path).strip():
            raise ValueError("Не указан model_path.")
        if self.bending_axis is not None and self.bending_axis.upper() not in {"X", "Y"}:
            raise ValueError("bending_axis должен быть X или Y.")
        for name, value in (
            ("min_wall_mm", self.min_wall_mm),
            ("min_hole_size_mm", self.min_hole_size_mm),
        ):
            if value is None and name == "min_wall_mm":
                continue
            if isinstance(value, bool) or not math.isfinite(float(value)) or float(value) <= 0:
                raise ValueError(f"{name} должен быть конечным числом > 0.")
        if isinstance(self.steps, bool) or not isinstance(self.steps, int) or self.steps < 1:
            raise ValueError("steps должен быть целым числом >= 1.")
        if isinstance(self.restarts, bool) or not isinstance(self.restarts, int) or self.restarts < 0:
            raise ValueError("restarts должен быть целым числом >= 0.")
        if isinstance(self.patience, bool) or not isinstance(self.patience, int) or self.patience < 1:
            raise ValueError("patience должен быть целым числом >= 1.")
        if self.optimizer not in {"auto", "L-BFGS-B", "Adam"}:
            raise ValueError("optimizer должен быть auto, L-BFGS-B или Adam.")


class CadQueryOptimizationAgent:
    """Runs a transparent inspect -> plan -> optimize -> verify workflow."""

    def __init__(self, request: AgentRequest):
        request.validate()
        self.request = request
        self.task_id = uuid.uuid4().hex[:12]
        self.started = time.perf_counter()
        self.events: List[Dict[str, Any]] = []
        self.output_dir = (
            Path(request.output_root).expanduser().resolve() / self.task_id
        )
        self.source_path = Path(request.model_path).expanduser().resolve()

    def _event(self, phase: str, status: str, message: str, **data: Any) -> None:
        self.events.append({
            "timestamp_unix": time.time(),
            "phase": phase,
            "status": status,
            "message": message,
            "data": data,
        })

    def _read_source(self) -> str:
        if not self.source_path.exists() or not self.source_path.is_file():
            raise FileNotFoundError(f"CAD-модель не найдена: {self.source_path}")
        size = self.source_path.stat().st_size
        if size <= 0:
            raise ValueError("Файл CAD-модели пуст.")
        if size > MAX_MODEL_BYTES:
            raise ValueError(
                f"Размер модели превышает лимит {MAX_MODEL_BYTES // (1024 * 1024)} МБ."
            )
        try:
            return self.source_path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Модель должна быть сохранена в UTF-8.") from exc

    @staticmethod
    def _resolve_axis(goal: str, explicit_axis: Optional[str]) -> Tuple[str, str]:
        if explicit_axis:
            axis = explicit_axis.upper()
            return axis, "ось задана явно в параметрах задачи"
        text = (goal or "").lower().replace("ё", "е")
        y_patterns = (
            r"\bi\s*_?\s*y\b",
            r"\bпо\s+(?:оси\s+)?y\b",
            r"\bотносительно\s+(?:оси\s+)?y\b",
            r"\by[- ]axis\b",
            r"\bось\s+y\b",
        )
        x_patterns = (
            r"\bi\s*_?\s*x\b",
            r"\bпо\s+(?:оси\s+)?x\b",
            r"\bотносительно\s+(?:оси\s+)?x\b",
            r"\bx[- ]axis\b",
            r"\bось\s+x\b",
        )
        if any(re.search(pattern, text) for pattern in y_patterns):
            return "Y", "ось Y определена по тексту цели"
        if any(re.search(pattern, text) for pattern in x_patterns):
            return "X", "ось X определена по тексту цели"
        return "X", "ось X используется по умолчанию; цель не задаёт ось однозначно"

    @staticmethod
    def _extract_wall_from_goal(goal: str) -> Optional[float]:
        """Conservative extraction of an explicit wall/ligament value from text."""
        text = (goal or "").lower().replace(",", ".")
        patterns = (
            r"(?:стенк\w*|перемычк\w*|зазор\w*).{0,35}?(\d+(?:\.\d+)?)\s*(?:мм|mm)",
            r"(\d+(?:\.\d+)?)\s*(?:мм|mm).{0,25}?(?:стенк\w*|перемычк\w*|зазор\w*)",
        )
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                value = float(match.group(1))
                if math.isfinite(value) and value > 0:
                    return value
        return None

    def inspect_model(self, source: str) -> Dict[str, Any]:
        candidates = optimizer_core.analyze_code(source)
        holes = [
            {
                "id": c.hole_id,
                "type": c.kind,
                "initial_size_mm": float(c.initial_b),
                "profile_area_mm2": float(c.S0),
                "center_mm": [float(c.initial_cx), float(c.initial_cy)],
            }
            for c in candidates
        ]
        return {
            "source_file": str(self.source_path),
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "source_size_bytes": len(source.encode("utf-8")),
            "hole_count": len(holes),
            "supported_hole_types": sorted({item["type"] for item in holes}),
            "holes": holes,
            "model_contract": {
                "result_variable": "result, part или model",
                "sketch_plane": "XY",
                "section_axis": "Z",
                "supported_profiles": ["circle", "rect", "slot2D", "ellipse", "polygon"],
                "center_required": True,
            },
        }

    def build_plan(self, analysis: Dict[str, Any]) -> Dict[str, Any]:
        axis, axis_reason = self._resolve_axis(self.request.goal, self.request.bending_axis)
        parsed_wall = self._extract_wall_from_goal(self.request.goal)
        if self.request.min_wall_mm is not None:
            min_wall = float(self.request.min_wall_mm)
            wall_reason = "значение min_wall_mm задано явно и имеет приоритет"
        elif parsed_wall is not None:
            min_wall = parsed_wall
            wall_reason = "значение извлечено из формулировки цели"
        else:
            min_wall = 2.0
            wall_reason = "используется значение по умолчанию 2.0 мм"
        return {
            "goal": self.request.goal,
            "objective": "maximize_centroidal_second_moment_of_area",
            "bending_axis": axis,
            "axis_selection_reason": axis_reason,
            "section_axis": "Z",
            "constraints": {
                "minimum_wall_mm": min_wall,
                "minimum_wall_selection_reason": wall_reason,
                "minimum_hole_size_mm": float(self.request.min_hole_size_mm),
                "preserve_profile_area": bool(self.request.preserve_area),
            },
            "execution": {
                "optimizer_requested": self.request.optimizer,
                "steps": self.request.steps,
                "restarts": self.request.restarts,
                "seed": self.request.seed,
                "save_stl": self.request.save_stl,
            },
            "model_summary": {
                "hole_count": analysis["hole_count"],
                "hole_types": analysis["supported_hole_types"],
            },
            "workflow": [
                "Проверить исходный Python/CadQuery-код и определить отверстия.",
                "Выбрать целевую ось и численные ограничения.",
                "Запустить оптимизацию размеров и координат отверстий.",
                "Повторно проверить B-Rep, зазоры, момент инерции и объём.",
                "Проверить наличие экспортов и сформировать итоговый отчёт.",
            ],
        }

    def run(self) -> Dict[str, Any]:
        """Execute the agent workflow and return a JSON-serializable result."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        result: Dict[str, Any] = {
            "agent": "CadQuery Optimization Agent",
            "agent_version": AGENT_VERSION,
            "task_id": self.task_id,
            "status": "running",
            "created_at_unix": time.time(),
            "request": asdict(self.request),
            "output_dir": str(self.output_dir),
        }
        try:
            self._event("intake", "running", "Загружаю CAD-модель.")
            source = self._read_source()
            result["input"] = {
                "path": str(self.source_path),
                "sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            }
            self._event("intake", "success", "CAD-модель загружена.", bytes=len(source.encode("utf-8")))

            self._event("inspection", "running", "Анализирую CadQuery-код и отверстия.")
            analysis = self.inspect_model(source)
            result["analysis"] = analysis
            self._event(
                "inspection", "success", "Анализ геометрических профилей завершён.",
                hole_count=analysis["hole_count"],
                profile_types=analysis["supported_hole_types"],
            )

            plan = self.build_plan(analysis)
            result["plan"] = plan
            self._event("planning", "success", "План оптимизации сформирован.", axis=plan["bending_axis"])

            self._event("optimization", "running", "Запускаю оптимизатор размеров и положений отверстий.")
            core_report, _ = optimizer_core.optimize_code(
                source=source,
                b_min_mm=plan["constraints"]["minimum_hole_size_mm"],
                section_axis=plan["section_axis"],
                bending_axis=plan["bending_axis"],
                steps=self.request.steps,
                output_dir=str(self.output_dir),
                min_wall=plan["constraints"]["minimum_wall_mm"],
                preserve_area=self.request.preserve_area,
                optimizer=self.request.optimizer,
                restarts=self.request.restarts,
                random_seed=self.request.seed,
                patience=self.request.patience,
                save_stl=self.request.save_stl,
            )
            result["optimization"] = core_report
            self._event(
                "optimization", "success", "Оптимизатор завершил расчёт.",
                improvement_percent=core_report["objective"]["relative_change_percent"],
                evaluations=core_report["optimizer"]["function_evaluations"],
            )

            self._event("verification", "running", "Проверяю ограничения и выходные файлы.")
            verification = self.verify_result(core_report)
            result["verification"] = verification
            if not verification["passed"]:
                raise RuntimeError("Контроль качества результата не пройден: " + "; ".join(verification["errors"]))
            self._event("verification", "success", "Все контрольные проверки пройдены.", artifacts=len(verification["artifacts"]))

            result["status"] = "success"
            result["summary"] = self._make_summary(core_report, plan)
            self._event("delivery", "success", "Результаты и агентный отчёт сформированы.")

        except Exception as exc:
            result["status"] = "failed"
            result["error"] = {
                "type": type(exc).__name__,
                "message": str(exc),
            }
            self._event("agent", "failed", str(exc), exception_type=type(exc).__name__)

        result["runtime_seconds"] = float(time.perf_counter() - self.started)
        result["events"] = self.events
        result["artifacts"] = self._collect_artifacts()
        result["agent_files"] = {
            "report": str(self.output_dir / "agent_report.json"),
            "trace": str(self.output_dir / "agent_trace.json"),
        }
        self._write_json(self.output_dir / "agent_trace.json", {"task_id": self.task_id, "events": self.events})
        self._write_json(self.output_dir / "agent_report.json", result)
        return result

    def verify_result(self, report: Dict[str, Any]) -> Dict[str, Any]:
        errors: List[str] = []
        warnings: List[str] = []
        objective = report.get("objective", {})
        constraints = report.get("constraints", {})
        volume = report.get("volume", {})

        initial_ix = objective.get("value_initial_mm4")
        final_ix = objective.get("value_optimized_mm4")
        if not self._finite_number(initial_ix) or not self._finite_number(final_ix):
            errors.append("Момент инерции содержит некорректное числовое значение.")
        elif float(final_ix) + 1e-8 < float(initial_ix):
            errors.append("Оптимизация ухудшила исходный момент инерции.")

        if constraints.get("final_violation_mm2") is None or not self._finite_number(constraints.get("final_violation_mm2")):
            errors.append("Не удалось подтвердить отсутствие геометрических нарушений.")
        elif float(constraints["final_violation_mm2"]) > 1e-10:
            errors.append("Итоговая модель нарушает ограничения по зазорам.")

        if report.get("status") != "success":
            errors.append("Ядро оптимизатора не сообщило об успешном завершении.")

        if volume.get("preserve_area"):
            relative_change = volume.get("relative_change")
            if not self._finite_number(relative_change) or float(relative_change) > 1e-5:
                errors.append("Изменение объёма превышает допуск при preserve_area=True.")

        artifact_report = self._check_files(report.get("outputs", {}))
        errors.extend(artifact_report["errors"])

        if self.request.save_stl and not artifact_report["stl_present"]:
            errors.append("Запрошенный STL-файл не создан.")

        improvement = float(objective.get("relative_change_percent", 0.0)) if self._finite_number(objective.get("relative_change_percent")) else 0.0
        if improvement <= 1e-8:
            warnings.append("Алгоритм не нашёл заметного улучшения; исходная геометрия сохранена как лучшее допустимое решение.")

        return {
            "passed": not errors,
            "errors": errors,
            "warnings": warnings,
            "checks": {
                "core_status_success": report.get("status") == "success",
                "objective_finite": self._finite_number(initial_ix) and self._finite_number(final_ix),
                "objective_not_degraded": self._finite_number(initial_ix) and self._finite_number(final_ix) and float(final_ix) + 1e-8 >= float(initial_ix),
                "clearance_violation_zero": self._finite_number(constraints.get("final_violation_mm2")) and float(constraints["final_violation_mm2"]) <= 1e-10,
                "volume_preserved_when_requested": (not volume.get("preserve_area")) or (self._finite_number(volume.get("relative_change")) and float(volume["relative_change"]) <= 1e-5),
                "required_artifacts_exist": not artifact_report["errors"],
            },
            "artifacts": artifact_report["artifacts"],
        }

    def _check_files(self, output_map: Dict[str, Any]) -> Dict[str, Any]:
        errors: List[str] = []
        artifacts: List[Dict[str, Any]] = []
        for name in ("before_step", "optimized_step", "optimized_model", "report"):
            raw_path = output_map.get(name)
            if not raw_path:
                errors.append(f"В отчёте отсутствует путь к артефакту {name}.")
                continue
            path = Path(raw_path)
            if not path.exists() or not path.is_file() or path.stat().st_size <= 0:
                errors.append(f"Артефакт {name} отсутствует или пуст: {path}")
                continue
            artifacts.append({"name": name, "path": str(path), "size_bytes": path.stat().st_size})
        stl_path = output_map.get("optimized_stl")
        stl_present = bool(stl_path and Path(stl_path).is_file() and Path(stl_path).stat().st_size > 0)
        if stl_present:
            path = Path(stl_path)
            artifacts.append({"name": "optimized_stl", "path": str(path), "size_bytes": path.stat().st_size})
        return {"errors": errors, "artifacts": artifacts, "stl_present": stl_present}

    def _collect_artifacts(self) -> List[Dict[str, Any]]:
        artifacts = []
        if self.output_dir.exists():
            for path in sorted(self.output_dir.iterdir()):
                if path.is_file() and path.name not in {"agent_report.json", "agent_trace.json"}:
                    artifacts.append({"name": path.name, "path": str(path), "size_bytes": path.stat().st_size})
        return artifacts

    @staticmethod
    def _finite_number(value: Any) -> bool:
        try:
            return not isinstance(value, bool) and math.isfinite(float(value))
        except (TypeError, ValueError, OverflowError):
            return False

    @staticmethod
    def _write_json(path: Path, data: Dict[str, Any]) -> None:
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )

    @staticmethod
    def _make_summary(report: Dict[str, Any], plan: Dict[str, Any]) -> Dict[str, Any]:
        objective = report["objective"]
        constraints = report["constraints"]
        volume = report["volume"]
        return {
            "goal": plan["goal"],
            "bending_axis": objective["bending_axis"],
            "holes_optimized": report["n_holes"],
            "initial_inertia_mm4": objective["value_initial_mm4"],
            "optimized_inertia_mm4": objective["value_optimized_mm4"],
            "improvement_percent": objective["relative_change_percent"],
            "minimum_wall_mm": constraints["min_wall_mm"],
            "minimum_final_wall_clearance_mm": constraints.get("final_min_wall_distance_mm"),
            "minimum_final_hole_clearance_mm": constraints.get("final_min_hole_distance_mm"),
            "volume_change_percent": 100.0 * float(volume["relative_change"]),
            "optimizer_used": report["optimizer"]["used"],
        }


def run_agent(request: AgentRequest | Dict[str, Any]) -> Dict[str, Any]:
    """Convenience entry point for Python applications."""
    if isinstance(request, dict):
        request = AgentRequest(**request)
    return CadQueryOptimizationAgent(request).run()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Автономный агент оптимизации CAD-моделей CadQuery",
        epilog=(
            "ВНИМАНИЕ: входная CAD-модель исполняется как Python-код. "
            "Используйте только доверенные файлы."
        ),
    )
    parser.add_argument("--input", required=True, help="Путь к доверенной CadQuery-модели .py")
    parser.add_argument("--output", default="cadquery_agent_runs", help="Корневая папка результатов")
    parser.add_argument("--goal", default="Максимизировать момент инерции по оси X")
    parser.add_argument("--bending-axis", choices=["X", "Y"], default=None, help="Явная целевая ось; перекрывает --goal")
    parser.add_argument("--min-wall", type=float, default=None, help="Минимальная толщина перемычки, мм (по умолчанию 2.0)")
    parser.add_argument("--b-min", type=float, default=2.0, help="Минимальный размер отверстия, мм")
    parser.add_argument("--steps", type=int, default=200)
    parser.add_argument("--restarts", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--patience", type=int, default=35)
    parser.add_argument("--optimizer", choices=["auto", "L-BFGS-B", "Adam"], default="auto")
    parser.add_argument("--no-preserve-area", action="store_false", dest="preserve_area")
    parser.add_argument("--no-stl", action="store_false", dest="save_stl")
    parser.set_defaults(preserve_area=True, save_stl=True)
    args = parser.parse_args()

    request = AgentRequest(
        model_path=args.input,
        output_root=args.output,
        goal=args.goal,
        bending_axis=args.bending_axis,
        min_wall_mm=args.min_wall,
        min_hole_size_mm=args.b_min,
        preserve_area=args.preserve_area,
        optimizer=args.optimizer,
        steps=args.steps,
        restarts=args.restarts,
        seed=args.seed,
        patience=args.patience,
        save_stl=args.save_stl,
    )
    result = run_agent(request)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if result["status"] == "success" else 2


if __name__ == "__main__":
    raise SystemExit(main())
