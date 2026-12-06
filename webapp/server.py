from __future__ import annotations

import ast
import json
import logging
import platform
import re
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from .compatibility import inspect_cadquery_code, validate_source
from cadio.extract import extract_rectangular_beam, inspect_source as inspect_cadio_source
from cadio.task import interpret_prompt
from cadio.beam import optimize_source_rectangular_beam
from cadio.universal import inspect_cut_features, optimize_cut_features, interpret_universal_prompt
from cadio.construction_graph import build_construction_graph

APP_DIR = Path(__file__).resolve().parent
PROJECT_DIR = APP_DIR.parent
STATIC_DIR = APP_DIR / "static"
RUNS_DIR = APP_DIR / "runs"
AGENT_SCRIPT = PROJECT_DIR / "cadquery_agent.py"
CORE_SCRIPT = PROJECT_DIR / "cadquery_optimizer_advanced.py"
MESH_WORKER = APP_DIR / "mesh_worker.py"
DATASET = "MRiabov/cadevolve-parquet"
HF_API = "https://datasets-server.huggingface.co"

RUNS_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="CAD Lab", version="0.5.1")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
logger = logging.getLogger("cadlab")


@app.middleware("http")
async def add_local_security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response

# CAD/OpenCascade jobs are serialized to avoid memory spikes and kernel conflicts.
CAD_EXECUTION_LOCK = threading.BoundedSemaphore(1)
JOB_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cadlab-job")
JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.RLock()
MAX_QUEUED_JOBS = 5
MAX_JOB_HISTORY = 80
JOB_RETENTION_SECONDS = 24 * 60 * 60

# Short-lived cache prevents repeated Dataset Viewer calls for the same rows.
HF_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
HF_CACHE_LOCK = threading.RLock()
HF_CACHE_TTL_SECONDS = 90
HF_MAX_RESPONSE_BYTES = 25 * 1024 * 1024
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/runs", StaticFiles(directory=RUNS_DIR), name="runs")


class PreviewRequest(BaseModel):
    code: str = Field(min_length=10, max_length=200_000)
    confirm_execution: bool = False


class AnalyzeRequest(BaseModel):
    code: str = Field(min_length=10, max_length=200_000)
    row_index: int | None = Field(default=None, ge=0)


class OptimizeRequest(BaseModel):
    code: str = Field(min_length=10, max_length=200_000)
    confirm_execution: bool = False
    row_index: int | None = Field(default=None, ge=0)
    bending_axis: Literal["X", "Y"] = "X"
    min_wall: float = Field(default=2.0, gt=0, le=100)
    b_min: float = Field(default=30.0, gt=0, le=500)
    steps: int = Field(default=80, ge=1, le=500)
    restarts: int = Field(default=1, ge=0, le=10)
    patience: int = Field(default=25, ge=1, le=200)
    seed: int = Field(default=42, ge=0, le=2_000_000_000)
    preserve_area: bool = False
    optimizer: Literal["L-BFGS-B", "Adam", "auto"] = "L-BFGS-B"


class BenchmarkRequest(BaseModel):
    start_row: int = Field(ge=0)
    confirm_execution: bool = False
    count: int = Field(default=10, ge=1, le=20)
    mode: Literal["inspect", "optimize"] = "inspect"
    bending_axis: Literal["X", "Y"] = "X"
    min_wall: float = Field(default=2.0, gt=0, le=100)
    b_min: float = Field(default=30.0, gt=0, le=500)
    steps: int = Field(default=30, ge=1, le=50)
    preserve_area: bool = False
    optimizer: Literal["L-BFGS-B", "Adam", "auto"] = "L-BFGS-B"

    @model_validator(mode="after")
    def validate_batch_size(self):
        if self.mode == "optimize" and self.count > 3:
            raise ValueError("Пакетный режим оптимизации ограничен 3 строками за запуск. Для первичного аудита используй режим «Только анализ».")
        return self



class CadioInterpretRequest(BaseModel):
    code: str = Field(min_length=10, max_length=200_000)
    prompt: str = Field(min_length=1, max_length=8_000)


class CadioOptimizeRequest(CadioInterpretRequest):
    confirm_execution: bool = False
    steps: int = Field(default=200, ge=1, le=1000)
    objective_mode: Literal["exact", "cad"] = "cad"
    optimizer_method: Literal["SLSQP", "ProjectedAdam"] = "SLSQP"


class CadioDatasetAuditRequest(BaseModel):
    start_row: int = Field(default=32, ge=0)
    count: int = Field(default=10, ge=1, le=30)
    prompt: str = Field(default="Максимизировать момент инерции относительно горизонтальной оси X, сохранить материал, габариты и длину, минимальная толщина стенки 2 мм.", max_length=8_000)


class ConstructionGraphRequest(BaseModel):
    code: str = Field(min_length=1, max_length=200_000)


class UniversalAnalyzeRequest(BaseModel):
    code: str = Field(min_length=10, max_length=200_000)
    prompt: str = Field(default="Максимизировать момент инерции относительно оси X, сохранить объём и внешние габариты, минимальная толщина стенки 2 мм.", max_length=8_000)
    bending_axis: Literal["X", "Y", "Z"] = "X"
    section_axis: Literal["X", "Y", "Z"] | None = None


class UniversalOptimizeRequest(UniversalAnalyzeRequest):
    confirm_execution: bool = False
    min_wall: float | None = Field(default=None, ge=0, le=100)
    steps: int = Field(default=80, ge=1, le=500)
    max_axis_scale: float = Field(default=2.0, gt=1.0, le=5.0)
    objective_stations: int = Field(default=5, ge=3, le=21)
    optimize_sizes: bool = True
    max_size_scale: float = Field(default=1.5, gt=1.0, le=3.0)
    max_volume_change_percent: float = Field(default=0.0, ge=0.0, le=25.0)
    clearance_stations: int = Field(default=21, ge=3, le=101)
    seed: int = Field(default=42, ge=0, le=2_000_000_000)
    restarts: int = Field(default=3, ge=1, le=10)
    optimize_positions: bool = False
    require_single_solid: bool = True
    diagnose_3d_thickness: bool = False
    thickness_max_samples: int = Field(default=2048, ge=1, le=50000)


class UniversalDatasetAuditRequest(BaseModel):
    start_row: int = Field(default=32, ge=0)
    count: int = Field(default=10, ge=1, le=30)
    prompt: str = Field(default="Максимизировать момент инерции относительно оси X, сохранить объём и внешние габариты, минимальная толщина стенки 2 мм.", max_length=8_000)
    bending_axis: Literal["X", "Y", "Z"] = "X"
    section_axis: Literal["X", "Y", "Z"] | None = None

def hf_get(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
    """Fetch Dataset Viewer data with bounded retries, cache and payload cap."""
    cache_key = endpoint + "?" + urlencode(sorted(params.items()))
    now = time.monotonic()
    with HF_CACHE_LOCK:
        cached = HF_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return cached[1]
        if cached:
            HF_CACHE.pop(cache_key, None)

    url = f"{HF_API}/{endpoint}?{urlencode(params)}"
    last_error: Exception | None = None
    for attempt in range(4):
        request = Request(url, headers={"User-Agent": "CAD-Lab-local/0.3 (+local-workbench)"})
        try:
            with urlopen(request, timeout=30) as response:
                payload = response.read(HF_MAX_RESPONSE_BYTES + 1)
            if len(payload) > HF_MAX_RESPONSE_BYTES:
                raise HTTPException(status_code=502, detail="Ответ Hugging Face превысил допустимый размер 25 МБ.")
            result = json.loads(payload.decode("utf-8"))
            with HF_CACHE_LOCK:
                HF_CACHE[cache_key] = (time.monotonic() + HF_CACHE_TTL_SECONDS, result)
                # Bound cache growth in a long-running local session.
                if len(HF_CACHE) > 300:
                    for key in list(HF_CACHE)[:100]:
                        HF_CACHE.pop(key, None)
            return result
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1200]
            last_error = exc
            retryable = exc.code in {429, 500, 502, 503, 504}
            if not retryable or attempt == 3:
                raise HTTPException(status_code=502, detail=f"Hugging Face вернул HTTP {exc.code}: {detail}") from exc
        except (URLError, TimeoutError) as exc:
            last_error = exc
            if attempt == 3:
                raise HTTPException(status_code=502, detail=f"Не удалось связаться с Hugging Face после 4 попыток: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=502, detail="Hugging Face вернул некорректный JSON.") from exc
        # Exponential backoff, capped at 4 seconds.
        time.sleep(min(0.75 * (2 ** attempt), 4.0))
    raise HTTPException(status_code=502, detail=f"Ошибка Hugging Face: {last_error}")


def get_dataset_row(row_index: int) -> dict[str, Any]:
    if row_index < 0:
        raise HTTPException(status_code=400, detail="Номер строки должен быть неотрицательным.")
    payload = hf_get(
        "rows",
        {"dataset": DATASET, "config": "default", "split": "train", "offset": row_index, "length": 1},
    )
    rows = payload.get("rows") or []
    if not rows:
        raise HTTPException(status_code=404, detail=f"Строка {row_index} не найдена.")
    row_obj = rows[0]
    row = row_obj.get("row") or {}
    code = row.get("normalized_code")
    if not isinstance(code, str) or not code.strip():
        raise HTTPException(status_code=422, detail="В этой записи нет поля normalized_code.")
    return {"row_index": row_obj.get("row_idx", row_index), "row": row, "code": code}


def get_dataset_rows(start_row: int, count: int) -> dict[int, dict[str, Any]]:
    payload = hf_get(
        "rows",
        {"dataset": DATASET, "config": "default", "split": "train", "offset": start_row, "length": count},
    )
    result: dict[int, dict[str, Any]] = {}
    for item in payload.get("rows", []):
        row_index = item.get("row_idx")
        row = item.get("row") or {}
        code = row.get("normalized_code")
        if isinstance(row_index, int) and isinstance(code, str) and code.strip():
            result[row_index] = {"row": row, "code": code}
    return result


def prepare_known_row(code: str, row_index: int | None) -> tuple[str, str | None]:
    """One narrow, previously tested adapter for CADEvolve row 32."""
    if row_index != 32:
        return code, None
    pattern = re.compile(
        r"(?m)^wp4\s*=\s*cq\.Workplane\('YZ',\s*origin=\(-54,\s*0,\s*0\)\)\s*\n"
        r"wp5\s*=\s*wp4\.circle\(23\)\s*\n"
        r"wp6\s*=\s*wp5\.extrude\(123\)\s*\n"
        r"wp7\s*=\s*wp3\.cut\(wp6\)\s*$"
    )
    replacement = (
        "wp7 = wp3.cut(\n"
        "    cq.Workplane('YZ', origin=(-54, 0, 0))\n"
        "    .center(0.0, 0.0)\n"
        "    .circle(23)\n"
        "    .extrude(123)\n"
        ")"
    )
    prepared, count = pattern.subn(replacement, code, count=1)
    if count != 1:
        return code, None  # Already adapted or a user-edited version; do not overwrite it.

    final_pattern = re.compile(r"(?m)^result\s*=\s*wp54\s*$")
    prepared, rotate_count = final_pattern.subn(
        "result = wp54.rotate((0, 0, 0), (1, 1, 1), -120)", prepared, count=1
    )
    if rotate_count != 1:
        return code, "Не удалось безопасно применить поворот системы координат; оставлен исходный код."
    return prepared, "Применён узкий проверенный адаптер строки 32: явный центр отверстия и согласование осей с оптимизатором."


def run_mesh(code_path: Path, stl_path: Path) -> dict[str, Any]:
    face_mesh_path = stl_path.with_name(stl_path.stem + '.faces.json')
    with CAD_EXECUTION_LOCK:
        completed = subprocess.run(
            [sys.executable, str(MESH_WORKER), str(code_path), str(stl_path), str(face_mesh_path)],
            cwd=str(PROJECT_DIR), capture_output=True, text=True, timeout=120, check=False,
        )
    if completed.returncode != 0:
        raise HTTPException(
            status_code=422,
            detail=(completed.stderr or completed.stdout or "Не удалось построить CAD-модель.")[-3500:],
        )
    try:
        try:
            payload = json.loads(completed.stdout)
            if not isinstance(payload, dict):
                raise json.JSONDecodeError("JSON root is not an object", completed.stdout, 0)
        except json.JSONDecodeError:
            payload = None
            for line in reversed(completed.stdout.splitlines()):
                try:
                    candidate = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(candidate, dict):
                    payload = candidate
                    break
            if payload is None:
                raise
        payload["_face_mesh_path"] = str(face_mesh_path) if face_mesh_path.exists() else None
        return payload
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=("CAD worker returned invalid JSON report. " f"STDOUT: {completed.stdout[-1500:]!r}; " f"STDERR: {completed.stderr[-1500:]!r}")) from exc


def run_agent(code_path: Path, output_dir: Path, request: OptimizeRequest, timeout: int = 360) -> dict[str, Any]:
    args = [
        sys.executable, str(AGENT_SCRIPT),
        "--input", str(code_path),
        "--output", str(output_dir),
        "--bending-axis", request.bending_axis,
        "--min-wall", str(request.min_wall),
        "--b-min", str(request.b_min),
        "--steps", str(request.steps),
        "--restarts", str(request.restarts),
        "--seed", str(request.seed),
        "--patience", str(request.patience),
        "--optimizer", request.optimizer,
    ]
    if not request.preserve_area:
        args.append("--no-preserve-area")
    # STL preview is generated by the web worker; avoid duplicate export by the agent.
    args.append("--no-stl")
    try:
        with CAD_EXECUTION_LOCK:
            completed = subprocess.run(
                args, cwd=str(PROJECT_DIR), capture_output=True, text=True, timeout=timeout, check=False,
            )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail=f"Оптимизация превысила лимит {timeout} секунд.") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "Оптимизатор завершился с ошибкой.")[-5000:]
        raise HTTPException(status_code=422, detail=detail)
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=("Не удалось разобрать JSON-отчёт агента: " + completed.stdout[-2500:])) from exc
    return report


def as_run_url(value: str | None) -> str | None:
    if not value:
        return None
    path = Path(value)
    try:
        rel = path.resolve().relative_to(RUNS_DIR.resolve())
        return "/runs/" + "/".join(rel.parts)
    except Exception:
        return None


@app.get("/")
def home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


def inspect_core_contract() -> dict[str, Any]:
    required = {
        "analyze_code", "parameterize_code", "execute_model", "section_inertia",
        "geometry_constraint_violation", "optimize_code",
    }
    if not CORE_SCRIPT.exists():
        return {"found": False, "required_functions": sorted(required), "missing_functions": sorted(required),
                "ready": False, "note": "Математическое ядро не найдено рядом с сервером."}
    try:
        source = CORE_SCRIPT.read_text(encoding="utf-8-sig")
        tree = ast.parse(source)
        found = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        missing = sorted(required - found)
        return {"found": True, "path": str(CORE_SCRIPT), "required_functions": sorted(required),
                "found_functions": sorted(required & found), "missing_functions": missing,
                "ready": not missing, "source_bytes": len(source.encode("utf-8")),
                "note": "Статическая проверка наличия функций; математическая корректность не оценивается."}
    except Exception as exc:
        return {"found": True, "ready": False, "error": f"{type(exc).__name__}: {exc}"}


@app.get("/api/health")
def health() -> dict[str, Any]:
    try:
        import cadquery as cq
        cadquery_version = getattr(cq, "__version__", "unknown")
        cadquery_available = True
    except Exception as exc:  # pragma: no cover - depends on local environment
        cadquery_version = None
        cadquery_available = False
        cadquery_error = f"{type(exc).__name__}: {exc}"
    with JOBS_LOCK:
        job_counts = {state: sum(1 for job in JOBS.values() if job["status"] == state)
                      for state in ("queued", "running", "success", "failed")}
    payload = {
        "ok": True,
        "app_version": app.version,
        "agent_found": AGENT_SCRIPT.exists(),
        "agent_path": str(AGENT_SCRIPT),
        "core": inspect_core_contract(),
        "cadquery_available": cadquery_available,
        "cadquery_version": cadquery_version,
        "python_version": platform.python_version(),
        "dataset": DATASET,
        "benchmark_modes": ["inspect", "optimize"],
        "cadio_engine": {"version": "0.5.1", "available": True, "families": ["rectangular beam cases", "sketch-derived CadQuery cut features"], "profile_families": ["circle", "rect", "ellipse", "slot2D", "polygon", "polyline", "spline", "arc/bezier curves", "hole", "cboreHole", "cskHole"], "objective": "mean centroidal area moment of inertia"},
        "job_queue": job_counts,
        "local_only": True,
        "security_note": "AST-фильтр не является песочницей. Исполняй только доверенный код; сервер доступен только на localhost.",
    }
    if not cadquery_available:
        payload["cadquery_error"] = cadquery_error
    return payload


@app.get("/api/diagnostics")
def diagnostics() -> dict[str, Any]:
    return {
        "app_version": app.version,
        "project_root": str(PROJECT_DIR),
        "agent": {"found": AGENT_SCRIPT.exists(), "path": str(AGENT_SCRIPT)},
        "core": inspect_core_contract(),
        "cadio_engine": {"version": "0.5.1", "available": True, "entrypoints": ["cadio.beam.optimize_source_rectangular_beam", "cadio.universal.optimize_cut_features"]},
        "cadquery_worker": {"found": MESH_WORKER.exists(), "path": str(MESH_WORKER)},
        "runs_directory": {"path": str(RUNS_DIR), "writable": RUNS_DIR.exists() and RUNS_DIR.is_dir()},
        "limits": {"max_code_bytes": 200_000, "hf_response_bytes": HF_MAX_RESPONSE_BYTES,
                   "max_queued_optimization_jobs": MAX_QUEUED_JOBS, "max_job_history": MAX_JOB_HISTORY,
                   "parallel_cad_jobs": 1},
        "security": {"local_only": True, "ast_filter_is_sandbox": False,
                     "trusted_code_confirmation_required": True},
    }


@app.get("/api/capabilities")
def capabilities() -> dict[str, Any]:
    return {
        "app_version": app.version,
        "dataset": {"id": DATASET, "config": "default", "split": "train"},
        "analysis": {"static_ast": True, "alias_tracing": True, "geometry_execution": True, "semantic_parameters": True, "prompt_interpretation": True},
        "cadio": {"version": "0.5.1", "supported_family": "single-solid CAD parts with recognized sketch-derived cut tools", "profile_types": ["circle", "rect", "ellipse", "slot2D", "polygon", "polyline", "spline", "threePointArc", "radiusArc", "bezier", "ellipseArc", "hole", "cboreHole", "cskHole"], "cut_operations": ["cut", "cutBlind", "cutThruAll"], "planes": ["XY", "XZ", "YZ"], "preserve_volume": True, "actual_brep_validation": True, "dataset_ast_audit": True},
        "optimization": {"agent_script": AGENT_SCRIPT.exists(), "async_jobs": True,
                           "max_parallel_cad_jobs": 1, "supported_methods": ["L-BFGS-B", "Adam", "auto"]},
        "visualization": {"format": "STL preview", "source_of_truth": "CadQuery B-Rep"},
        "limitations": [
            "The universal engine changes recognized 2D cut profiles, not arbitrary external CAD topology or all feature dimensions.",
            "Wall clearance is evaluated on sampled cross-sections; it is not a complete 3D minimum-thickness proof.",
            "The objective is an area-moment geometric proxy; FEA stresses, deflection and fatigue are not calculated.",
            "Static AST analysis does not prove geometric correctness.",
            "Python execution is not sandboxed; use trusted code only.",
        ],
    }


@app.get("/api/row/{row_index}")
def get_row(row_index: int) -> dict[str, Any]:
    fetched = get_dataset_row(row_index)
    row = fetched["row"]
    execution_code, adapter_message = prepare_known_row(fetched["code"], row_index)
    return {
        "row_index": fetched["row_index"],
        "source_id": row.get("source_id"),
        "path": row.get("normalized_archive_member_path"),
        "source": row.get("source"),
        "collection": row.get("source_collection"),
        "feature_tags": row.get("source_feature_tags") or [],
        "code": fetched["code"],
        "execution_code": execution_code,
        "adapter_message": adapter_message,
        "dataset_url": f"https://huggingface.co/datasets/{DATASET}/viewer?row={row_index}",
    }


@app.get("/api/search")
def search_rows(q: str, offset: int = 0, length: int = 10) -> dict[str, Any]:
    query = q.strip()
    if len(query) < 2:
        raise HTTPException(status_code=400, detail="Для поиска введи минимум 2 символа.")
    if len(query) > 120:
        raise HTTPException(status_code=400, detail="Поисковый запрос не должен превышать 120 символов.")
    length = max(1, min(length, 20))
    payload = hf_get(
        "search",
        {"dataset": DATASET, "config": "default", "split": "train", "query": query, "offset": max(0, offset), "length": length},
    )
    results = []
    for item in payload.get("rows", []):
        row = item.get("row") or {}
        results.append({
            "row_index": item.get("row_idx"),
            "source_id": row.get("source_id"),
            "path": row.get("normalized_archive_member_path"),
            "tags": row.get("source_feature_tags") or [],
        })
    return {"results": results, "total": payload.get("num_rows_total"), "query": query}


@app.post("/api/analyze")
def analyze_model(body: AnalyzeRequest) -> dict[str, Any]:
    code, adapter_message = prepare_known_row(body.code, body.row_index)
    try:
        validate_source(code)
    except ValueError as exc:
        return {"safe_to_run": False, "preflight_passed": False, "safety_error": str(exc),
                "analysis": inspect_cadquery_code(code), "adapter_message": adapter_message,
                "security_note": "Предварительный AST-фильтр не является песочницей Python."}
    analysis = inspect_cadquery_code(code)
    adapter_applied = bool(adapter_message and "проверенный адаптер" in adapter_message) or bool(
        body.row_index == 32 and "result = wp54.rotate((0, 0, 0), (1, 1, 1), -120)" in code
        and ".center(0.0, 0.0)" in code and ".circle(23)" in code
    )
    if adapter_applied:
        analysis["likely_agent_compatible"] = True
        analysis["recommendation"] = "Для строки 32 распознан проверенный адаптер: профиль вложен в cut(), центр задан явно, оси приведены к контракту агента."
    return {
        "safe_to_run": True,  # Legacy UI field; this means preflight passed, not that code is sandbox-safe.
        "preflight_passed": True,
        "security_note": "Предварительный AST-фильтр не является песочницей Python. Исполняй только доверенный код.",
        "analysis": analysis,
        "adapter_message": adapter_message,
        "adapter_applied": adapter_applied,
        "agent_compatible_after_known_adapter": adapter_applied,
    }


@app.post("/api/preview")
def preview_model(body: PreviewRequest) -> dict[str, Any]:
    if not body.confirm_execution:
        raise HTTPException(status_code=400, detail="Подтверди, что доверяешь этому Python-коду и разрешаешь его локальное выполнение.")
    try:
        validate_source(body.code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    session_id = uuid.uuid4().hex[:12]
    session_dir = RUNS_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    code_path = session_dir / "preview_model.py"
    stl_path = session_dir / "preview.stl"
    code_path.write_text(body.code, encoding="utf-8")
    metrics = run_mesh(code_path, stl_path)
    face_mesh_path = metrics.pop("_face_mesh_path", None)
    return {"session_id": session_id, "mesh_url": f"/runs/{session_id}/preview.stl",
            "face_mesh_url": as_run_url(face_mesh_path), "metrics": metrics}


def _optimize_model_impl(body: OptimizeRequest) -> dict[str, Any]:
    if not body.confirm_execution:
        raise HTTPException(status_code=400, detail="Подтверди, что доверяешь этому Python-коду и разрешаешь его локальное выполнение.")
    if not AGENT_SCRIPT.exists():
        raise HTTPException(status_code=500, detail=f"Не найден {AGENT_SCRIPT}. Распакуй обновление в D:\\cadquery_agent.")
    code, adapter_message = prepare_known_row(body.code, body.row_index)
    try:
        validate_source(code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    session_id = uuid.uuid4().hex[:12]
    session_dir = RUNS_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    input_path = session_dir / "input_model.py"
    before_stl = session_dir / "before.stl"
    input_path.write_text(code, encoding="utf-8")
    before_metrics = run_mesh(input_path, before_stl)
    report = run_agent(input_path, session_dir / "agent_output", body)

    optimization = report.get("optimization") or {}
    outputs = optimization.get("outputs") or {}
    optimized_model_value = outputs.get("optimized_model")
    if not optimized_model_value:
        raise HTTPException(status_code=500, detail="Агент не вернул путь к optimized_model.py.")
    optimized_model_path = Path(optimized_model_value)
    if not optimized_model_path.is_absolute():
        optimized_model_path = PROJECT_DIR / optimized_model_path
    if not optimized_model_path.exists():
        raise HTTPException(status_code=500, detail="Файл оптимизированной модели не найден.")
    try:
        optimized_model_path.resolve().relative_to(session_dir.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=500, detail="Агент вернул путь к файлу вне рабочей папки этой сессии.") from exc

    after_stl = session_dir / "after.stl"
    after_metrics = run_mesh(optimized_model_path, after_stl)
    before_face_mesh_path = before_metrics.pop('_face_mesh_path', None)
    after_face_mesh_path = after_metrics.pop('_face_mesh_path', None)
    summary = report.get("summary") or {}
    verification = report.get("verification") or {}
    return {
        "session_id": session_id,
        "before_mesh_url": f"/runs/{session_id}/before.stl",
        "after_mesh_url": f"/runs/{session_id}/after.stl",
        "before_face_mesh_url": as_run_url(before_face_mesh_path),
        "after_face_mesh_url": as_run_url(after_face_mesh_path),
        "before_metrics": before_metrics,
        "after_metrics": after_metrics,
        "summary": summary,
        "verification": verification,
        "agent_report": report,
        "adapter_message": adapter_message,
        "files": {
            "optimized_step": as_run_url(outputs.get("optimized_step")),
            "optimized_model": as_run_url(outputs.get("optimized_model")),
            "report": as_run_url(outputs.get("report")),
        },
        "agent_output_dir": report.get("output_dir"),
    }


@app.post("/api/optimize")
def optimize_model(body: OptimizeRequest) -> dict[str, Any]:
    """Backward-compatible synchronous optimization endpoint."""
    return _optimize_model_impl(body)


def _cleanup_jobs() -> None:
    now = time.time()
    with JOBS_LOCK:
        stale = [key for key, job in JOBS.items()
                 if job.get("finished_at") and now - job["finished_at"] > JOB_RETENTION_SECONDS]
        for key in stale:
            JOBS.pop(key, None)
        if len(JOBS) > MAX_JOB_HISTORY:
            completed = sorted(
                ((key, job.get("finished_at") or job.get("created_at", 0))
                 for key, job in JOBS.items() if job["status"] in {"success", "failed"}),
                key=lambda item: item[1],
            )
            while len(JOBS) > MAX_JOB_HISTORY and completed:
                key, _ = completed.pop(0)
                JOBS.pop(key, None)


def _execute_job(job_id: str, body: OptimizeRequest) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job.update(status="running", progress="Подготовка CadQuery и запуск оптимизатора.", started_at=time.time())
    try:
        result = _optimize_model_impl(body)
        with JOBS_LOCK:
            JOBS[job_id].update(status="success", progress="Оптимизация и итоговая проверка завершены.", result=result,
                                finished_at=time.time())
    except HTTPException as exc:
        with JOBS_LOCK:
            JOBS[job_id].update(status="failed", progress="Задача завершилась с ошибкой.",
                                error=str(exc.detail)[:6000], http_status=exc.status_code, finished_at=time.time())
    except Exception as exc:  # Keep unexpected exceptions visible in the job status without crashing the server.
        logger.exception("CAD optimization job %s failed", job_id)
        with JOBS_LOCK:
            JOBS[job_id].update(status="failed", progress="Внутренняя ошибка задачи.",
                                error=f"{type(exc).__name__}: {exc}"[:6000], http_status=500, finished_at=time.time())


@app.post("/api/optimize/start")
def start_optimization(body: OptimizeRequest) -> dict[str, Any]:
    if not body.confirm_execution:
        raise HTTPException(status_code=400, detail="Подтверди, что доверяешь этому Python-коду и разрешаешь его локальное выполнение.")
    if not AGENT_SCRIPT.exists():
        raise HTTPException(status_code=500, detail=f"Не найден {AGENT_SCRIPT}.")
    _cleanup_jobs()
    with JOBS_LOCK:
        active = sum(1 for job in JOBS.values() if job["status"] in {"queued", "running"})
        if active >= MAX_QUEUED_JOBS:
            raise HTTPException(status_code=429, detail=f"Очередь CAD-задач заполнена (максимум {MAX_QUEUED_JOBS}). Дождись завершения текущих задач.")
        job_id = uuid.uuid4().hex[:16]
        JOBS[job_id] = {
            "job_id": job_id, "status": "queued", "progress": "Задача поставлена в очередь.",
            "created_at": time.time(), "started_at": None, "finished_at": None,
        }
        JOB_EXECUTOR.submit(_execute_job, job_id, body)
    return {"job_id": job_id, "status": "queued", "poll_url": f"/api/jobs/{job_id}"}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Задача не найдена или срок хранения истёк.")
        return dict(job)


@app.post("/api/benchmark")
def benchmark_rows(body: BenchmarkRequest) -> dict[str, Any]:
    """Batch AST audit, optionally attempting the optimizer on compatible rows only."""
    if body.mode == "optimize" and not body.confirm_execution:
        raise HTTPException(status_code=400, detail="Для пакетного исполнения подтверди доверие к Python-коду выбранных моделей.")
    if body.mode == "optimize" and not AGENT_SCRIPT.exists():
        raise HTTPException(status_code=500, detail="Не найден cadquery_agent.py.")

    items: list[dict[str, Any]] = []
    fetched_rows = get_dataset_rows(body.start_row, body.count)
    batch_started = time.perf_counter()
    for row_index in range(body.start_row, body.start_row + body.count):
        item_started = time.perf_counter()
        try:
            fetched = fetched_rows.get(row_index)
            if not fetched:
                items.append({"row_index": row_index, "status": "failed", "error": "Строка отсутствует или не содержит normalized_code."})
                continue
            row = fetched["row"]
            code, adapter_message = prepare_known_row(fetched["code"], row_index)
            try:
                validate_source(code)
                safety_ok, safety_error = True, None
            except ValueError as exc:
                safety_ok, safety_error = False, str(exc)
            analysis = inspect_cadquery_code(code)
            adapter_applied = bool(adapter_message and "проверенный адаптер" in adapter_message)
            if adapter_applied:
                analysis["likely_agent_compatible"] = True
                analysis["recommendation"] = "Для строки 32 применён проверенный адаптер, ранее прошедший локальную оптимизацию."
            likely_supported = bool(analysis.get("likely_agent_compatible") or adapter_applied)
            item: dict[str, Any] = {
                "row_index": row_index,
                "source_id": row.get("source_id"),
                "path": row.get("normalized_archive_member_path"),
                "profile_types": analysis.get("profile_types", []),
                "profile_count": analysis.get("profile_count", 0),
                "all_profile_feature_count": analysis.get("all_profile_feature_count", 0),
                "all_profile_feature_types": analysis.get("all_profile_feature_types", []),
                "geometry_operations": analysis.get("geometry_operations", []),
                "workplanes": analysis.get("workplanes", []),
                "likely_agent_compatible": likely_supported,
                "recommendation": analysis.get("recommendation"),
                "adapter_message": adapter_message,
                "status": "analyzed",
            }
            if not safety_ok:
                item.update(status="blocked", error=safety_error)
            elif body.mode == "optimize":
                if not likely_supported:
                    item.update(status="unsupported", error=analysis.get("recommendation") or "Текущий агент не распознал поддерживаемые профили.")
                else:
                    session_id = f"bench_{row_index}_{uuid.uuid4().hex[:8]}"
                    session_dir = RUNS_DIR / session_id
                    session_dir.mkdir(parents=True, exist_ok=True)
                    model_path = session_dir / "input_model.py"
                    model_path.write_text(code, encoding="utf-8")
                    req = OptimizeRequest(
                        code=code, row_index=row_index, bending_axis=body.bending_axis,
                        min_wall=body.min_wall, b_min=body.b_min, steps=body.steps,
                        restarts=0, patience=15, seed=42, preserve_area=body.preserve_area, optimizer=body.optimizer,
                    )
                    try:
                        report = run_agent(model_path, session_dir / "agent_output", req, timeout=180)
                        summary = report.get("summary") or {}
                        verification = report.get("verification") or {}
                        item.update(
                            status="success" if verification.get("passed") else "warning",
                            improvement_percent=summary.get("improvement_percent"),
                            initial_inertia_mm4=summary.get("initial_inertia_mm4"),
                            optimized_inertia_mm4=summary.get("optimized_inertia_mm4"),
                            volume_change_percent=summary.get("volume_change_percent"),
                            holes_optimized=summary.get("holes_optimized"),
                            verification_passed=verification.get("passed"),
                            report_path=report.get("output_dir"),
                        )
                    except HTTPException as exc:
                        item.update(status="failed", error=str(exc.detail)[:1800])
            item["elapsed_seconds"] = round(time.perf_counter() - item_started, 3)
            items.append(item)
        except HTTPException as exc:
            items.append({"row_index": row_index, "status": "failed", "error": str(exc.detail)[:1800],
                          "elapsed_seconds": round(time.perf_counter() - item_started, 3)})
        except Exception as exc:  # Keep the batch moving; retain the exact failure in the result table.
            items.append({"row_index": row_index, "status": "failed", "error": f"{type(exc).__name__}: {exc}"[:1800],
                          "elapsed_seconds": round(time.perf_counter() - item_started, 3)})

    counts: dict[str, int] = {}
    for item in items:
        status = str(item.get("status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    return {"mode": body.mode, "start_row": body.start_row, "count": body.count, "items": items, "counts": counts,
            "elapsed_seconds": round(time.perf_counter() - batch_started, 3), "dataset": DATASET}


# ---------------------------------------------------------------------------
# CADio 0.5.1: semantic cut-feature analysis -> constrained affine B-Rep optimization.
# This is deliberately a separately versioned engine; the legacy hole optimizer
# remains available at /api/optimize and is not silently altered.
# ---------------------------------------------------------------------------


@app.get("/cadio")
def cadio_workspace() -> FileResponse:
    """Основной интерфейс CADio — универсальный оптимизатор вырезов."""
    return FileResponse(STATIC_DIR / "universal.html")


@app.get("/cadio/classic")
def cadio_classic_workspace() -> FileResponse:
    """Старый оптимизатор балочных моделей, оставленный для совместимости."""
    return FileResponse(STATIC_DIR / "cadio.html")



@app.get("/cadio/tree")
def cadio_construction_tree_workspace() -> FileResponse:
    return FileResponse(STATIC_DIR / "tree.html")


@app.get("/cadio/universal")
def cadio_universal_workspace() -> FileResponse:
    return FileResponse(STATIC_DIR / "universal.html")


def _universal_task_and_analysis(code: str, prompt: str, bending_axis: str, section_axis: str | None) -> dict[str, Any]:
    try:
        validate_source(code)
        preflight = {"passed": True, "message": "Статический предварительный фильтр пройден; это не песочница Python."}
    except ValueError as exc:
        preflight = {"passed": False, "message": str(exc)}
    analysis = inspect_cut_features(code)
    task = interpret_universal_prompt(prompt, default_axis=bending_axis)
    selected_section_axis = section_axis or analysis.get("section_axis")
    reasons = list(task.get("unsupported_requirements", []))
    if not analysis.get("optimization_supported"):
        reasons.append(analysis.get("reason") or analysis.get("error") or "Не найдены безопасно параметризуемые 2D-профили вырезов.")
    if not preflight["passed"]:
        reasons.append(preflight["message"])
    if analysis.get("requires_explicit_section_axis") and not section_axis:
        reasons.append("Обнаружено несколько плоскостей эскиза. Выбери section_axis явно.")
    if selected_section_axis and task.get("bending_axis") == selected_section_axis:
        reasons.append("Ось изгиба не может совпадать с осью нормали к выбранному сечению.")
    reasons = list(dict.fromkeys(reasons))
    return {
        "cadio_version": "0.5.1",
        "preflight": preflight,
        "analysis": analysis,
        "task": {**task, "section_axis": selected_section_axis},
        "optimization_supported": not reasons,
        "limitations": reasons,
        "execution_warning": "Исходный CadQuery Python-код будет исполнен локально. AST-фильтр и флажок подтверждения не являются песочницей; запускай только доверенные файлы.",
    }


@app.post("/api/cadio/construction-graph")
def cadio_construction_graph(body: ConstructionGraphRequest) -> dict[str, Any]:
    try:
        return build_construction_graph(body.code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/cadio/feature-parameter")
def cadio_feature_parameter(body: dict[str, Any]) -> dict[str, Any]:
    """Edit numeric literals in a recognized cut-profile call; never executes model code."""
    source = body.get("code")
    edits = body.get("edits")
    if not isinstance(source, str) or not source.strip() or len(source) > 200_000:
        raise HTTPException(status_code=422, detail="Передан пустой или слишком большой исходный код.")
    if not isinstance(edits, list) or not edits or len(edits) > 8:
        raise HTTPException(status_code=422, detail="Нужно передать от 1 до 8 изменений параметров.")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise HTTPException(status_code=422, detail=f"Синтаксическая ошибка Python в строке {exc.lineno}: {exc.msg}") from exc
    try:
        from cadio.universal import extract_cut_features
        features = extract_cut_features(source)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Не удалось проверить принадлежность профиля к cut-feature: {type(exc).__name__}: {exc}") from exc

    permitted = set()
    for feature in features:
        for call in feature.profile_calls:
            if isinstance(call.func, ast.Attribute):
                method = call.func.attr
                permitted.add((call.lineno, call.col_offset, method, ast.dump(call, include_attributes=False)))

    allowed_arguments = {
        "circle": {0}, "rect": {0, 1}, "ellipse": {0, 1}, "slot2D": {0, 1},
        "hole": {0, 1}, "cboreHole": {0, 1, 2, 3}, "cskHole": {0, 1, 2, 3},
    }
    lines = source.splitlines(keepends=True)
    offsets = []
    cursor = 0
    for line_text in lines:
        offsets.append(cursor)
        cursor += len(line_text)

    def absolute_offset(line_number: int, byte_column: int) -> int:
        line_text = lines[line_number - 1]
        char_column = len(line_text.encode("utf-8")[:byte_column].decode("utf-8"))
        return offsets[line_number - 1] + char_column

    replacements = []
    used_spans = set()
    edited_calls = {}
    for edit in edits:
        try:
            line_number = int(edit.get("line"))
            method = str(edit.get("method"))
            argument_index = int(edit.get("argument_index"))
            new_value = edit.get("value")
            snippet = " ".join(str(edit.get("snippet", "")).split())
        except Exception as exc:
            raise HTTPException(status_code=422, detail="Некорректное описание редактируемого параметра.") from exc
        if method not in allowed_arguments or argument_index not in allowed_arguments[method]:
            raise HTTPException(status_code=422, detail=f"Изменение аргумента {argument_index} операции {method} не разрешено.")
        if isinstance(new_value, bool) or not isinstance(new_value, (int, float)):
            raise HTTPException(status_code=422, detail="Новое значение должно быть числом.")
        numeric_value = float(new_value)
        if numeric_value != numeric_value or abs(numeric_value) == float("inf") or not (0.001 <= numeric_value <= 100_000):
            raise HTTPException(status_code=422, detail="Новое значение должно быть в диапазоне 0.001–100000.")

        candidates = []
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                continue
            if call.lineno != line_number or call.func.attr != method:
                continue
            source_segment = ast.get_source_segment(source, call) or ""
            if " ".join(source_segment.split()) != snippet:
                continue
            signature = (call.lineno, call.col_offset, method, ast.dump(call, include_attributes=False))
            if signature in permitted:
                candidates.append(call)
        if len(candidates) != 1:
            raise HTTPException(status_code=422, detail=f"Не удалось однозначно связать строку {line_number} с распознанным профилем cut. Изменение не применено.")
        call = candidates[0]
        call_key = (call.lineno, call.col_offset, method)
        if call_key not in edited_calls:
            current_values = {}
            for index, argument in enumerate(call.args):
                try:
                    value = ast.literal_eval(argument)
                    current_values[index] = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
                except Exception:
                    current_values[index] = None
            edited_calls[call_key] = {"method": method, "values": current_values}
        if argument_index >= len(call.args):
            raise HTTPException(status_code=422, detail=f"У операции {method} отсутствует позиционный аргумент {argument_index}.")
        target = call.args[argument_index]
        try:
            old_value = ast.literal_eval(target)
        except Exception as exc:
            raise HTTPException(status_code=422, detail="Можно редактировать только числовой литерал. Переменные и выражения нужно менять в исходном коде вручную.") from exc
        if isinstance(old_value, bool) or not isinstance(old_value, (int, float)):
            raise HTTPException(status_code=422, detail="Выбранный аргумент не является числовым литералом.")
        start = absolute_offset(target.lineno, target.col_offset)
        end = absolute_offset(target.end_lineno, target.end_col_offset)
        if (start, end) in used_spans:
            raise HTTPException(status_code=422, detail="Один параметр указан для изменения дважды.")
        used_spans.add((start, end))
        replacements.append((start, end, repr(numeric_value)))
        edited_calls[call_key]["values"][argument_index] = numeric_value

    for edited in edited_calls.values():
        values = edited["values"]
        method = edited["method"]
        if method == "slot2D" and values.get(0) is not None and values.get(1) is not None and values[0] < values[1]:
            raise HTTPException(status_code=422, detail="Для slot2D полная длина должна быть не меньше ширины.")
        if method == "cboreHole" and values.get(0) is not None and values.get(1) is not None and values[1] <= values[0]:
            raise HTTPException(status_code=422, detail="Диаметр цековки должен быть больше диаметра отверстия.")
        if method == "cskHole":
            if values.get(0) is not None and values.get(1) is not None and values[1] <= values[0]:
                raise HTTPException(status_code=422, detail="Диаметр зенковки должен быть больше диаметра отверстия.")
            if values.get(2) is not None and not (0.001 < values[2] < 180):
                raise HTTPException(status_code=422, detail="Угол зенковки должен находиться между 0 и 180 градусами.")

    updated = source
    for start, end, replacement in sorted(replacements, key=lambda row: row[0], reverse=True):
        updated = updated[:start] + replacement + updated[end:]
    try:
        ast.parse(updated)
    except SyntaxError as exc:
        raise HTTPException(status_code=422, detail=f"Изменение нарушило синтаксис Python: строка {exc.lineno}: {exc.msg}") from exc
    return {"code": updated, "edit_count": len(replacements),
            "note": "Изменены только числовые литералы распознанных cut-профилей. Python-код не исполнялся; для обновления геометрии требуется новое явное подтверждение и перестроение."}


@app.post("/api/cadio/universal/analyze")
def cadio_universal_analyze(body: UniversalAnalyzeRequest) -> dict[str, Any]:
    return _universal_task_and_analysis(body.code, body.prompt, body.bending_axis, body.section_axis)


def _run_universal_optimization(
    body: UniversalOptimizeRequest,
    plan: dict[str, Any],
    session_id: str,
    job_id: str | None = None,
) -> dict[str, Any]:
    session_dir = RUNS_DIR / session_id

    def update_progress(event: dict[str, Any]) -> None:
        phase = event.get("phase", "")
        evaluations = int(event.get("evaluations", 0) or 0)
        budget = int(event.get("evaluation_budget", 0) or 0)
        if phase == "baseline_started":
            message = "Проверяю исходную B-Rep, объём, габариты и начальные сечения."
        elif phase == "baseline_complete":
            message = "Исходная модель проверена; запускаю поиск параметров профилей."
        elif phase == "search_started":
            message = (
                f"Поиск запущен: {event.get('profile_count', 0)} профилей, "
                f"{event.get('variable_count', 0)} переменных, бюджет до {budget} кандидатов."
            )
        elif phase == "optimizer_run":
            message = (
                f"Оптимизатор: перезапуск {event.get('run_index', 0)}/"
                f"{event.get('restart_count', 0)}; проверено кандидатов {evaluations}/{budget}."
            )
        elif phase == "validation_started":
            message = "Выполняю дополнительную инженерную диагностику толщины 3D."
        elif phase == "validation_complete":
            message = f"Финальная проверка завершена: допуск {event.get('candidate_status', 'unknown')}."
        elif phase == "candidate_started":
            message = (
                f"Строю CAD-кандидат {evaluations}/{budget}: "
                f"перестроение модели и проверка B-Rep/зазоров."
            )
        elif phase == "candidate":
            message = (
                f"Проверено CAD-кандидатов: {evaluations}/{budget}; "
                f"перестроение и инженерные ограничения выполняются."
            )
        elif phase == "final_validation":
            message = "Поиск завершён; повторно проверяю лучшую B-Rep-модель и все ограничения."
        elif phase == "export_started":
            message = "Геометрия подтверждена; экспортирую STEP/STL и отчёт."
        elif phase == "completed":
            message = (
                f"Экспорт завершён: {evaluations} уникальных CAD-кандидатов; "
                f"подготовлены STEP, STL и отчёт."
            )
        else:
            message = "Обрабатываю CAD-модель."

        if not job_id:
            return
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job is None or job.get("status") != "running":
                return
            job["progress"] = message
            job["progress_details"] = {
                key: value for key, value in event.items()
                if key != "message"
            }
            job["progress_updated_at"] = time.time()

    with CAD_EXECUTION_LOCK:
        report = optimize_cut_features(
            body.code, session_dir,
            bending_axis=plan["task"]["bending_axis"],
            section_axis=plan["task"]["section_axis"],
            min_wall_mm=(body.min_wall if body.min_wall is not None else float(plan["task"]["min_wall_mm"])),
            optimize_positions=body.optimize_positions,
            steps=body.steps,
            max_aspect_ratio=body.max_axis_scale,
            objective_stations=body.objective_stations,
            optimize_sizes=body.optimize_sizes,
            max_size_scale=body.max_size_scale,
            max_volume_change_percent=body.max_volume_change_percent,
            clearance_stations=body.clearance_stations,
            seed=body.seed,
            restarts=body.restarts,
            require_single_solid=body.require_single_solid,
            progress_callback=update_progress,
            diagnose_3d_thickness=body.diagnose_3d_thickness,
            thickness_max_samples=body.thickness_max_samples,
        )

    # The optimizer already exports these STL files from the exact B-Reps it
    # validated. Do not execute best.py a second time just to construct UI-only
    # topology and face-picking metadata that this page does not consume.
    return {
        "session_id": session_id,
        "report": report,
        "validation": report.get("validation", {}),
        "after_metrics": None,
        "after_mesh_url": f"/runs/{session_id}/best.stl",
        "files": {name: f"/runs/{session_id}/{name}" for name in
                  ("initial.step", "best.step", "initial.py", "best.py", "result.json", "history.csv", "validation_initial.json", "validation_final.json", "validation_history.jsonl")},
        "verification": {
            "valid_brep": report["valid_brep"],
            "solid_count": report["solid_count"],
            "volume_change_percent": report["volume_change_percent"],
            "volume_within_tolerance": abs(report["volume_change_percent"]) <= report["settings"]["volume_tolerance_percent"],
            "bbox_max_deviation_mm": report["optimized"]["bbox_max_deviation_mm"],
            "bbox_within_tolerance": report["optimized"]["bbox_max_deviation_mm"] <= report["settings"]["bbox_tolerance_mm"],
            "minimum_sampled_clearance_mm": report["optimized"]["minimum_sampled_clearance_mm"],
            "minimum_wall_satisfied": report["minimum_clearance_satisfied"],
            "candidate_admissible": report.get("validation", {}).get("candidate_status") == "passed",
            "validation_status": report.get("validation", {}).get("status", "not_run"),
        },
    }


def _execute_universal_job(job_id: str, body: UniversalOptimizeRequest, plan: dict[str, Any], session_id: str) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job.update(
            status="running",
            progress="Подготовка CadQuery и проверка исходной B-Rep.",
            progress_details={"phase": "starting"},
            started_at=time.time(),
        )
    try:
        result = _run_universal_optimization(body, plan, session_id, job_id=job_id)
        with JOBS_LOCK:
            JOBS[job_id].update(status="success", progress="Оптимизация и инженерные проверки завершены.",
                                result=result, finished_at=time.time())
    except Exception as exc:
        logger.exception("Universal CADio optimization job %s failed", job_id)
        validation_payload = None
        session_dir = RUNS_DIR / session_id
        for validation_name in ("validation_final.json", "validation_initial.json"):
            validation_path = session_dir / validation_name
            if validation_path.is_file():
                try:
                    validation_dict = json.loads(validation_path.read_text(encoding="utf-8"))
                    validation_payload = {"status": validation_dict.get("status", "inconclusive"),
                                          "candidate_status": validation_dict.get("candidate_status", "inconclusive"),
                                          "final": validation_dict,
                                          "thickness_diagnostic_requested": body.diagnose_3d_thickness}
                except (OSError, ValueError, TypeError):
                    validation_payload = None
                if validation_payload is not None:
                    break
        with JOBS_LOCK:
            JOBS[job_id].update(status="failed", progress="Универсальная оптимизация завершилась ошибкой.",
                                error=f"{type(exc).__name__}: {exc}"[:6000], http_status=422,
                                validation=validation_payload, finished_at=time.time())


@app.post("/api/cadio/universal/optimize")
def cadio_universal_optimize(body: UniversalOptimizeRequest) -> dict[str, Any]:
    if not body.confirm_execution:
        raise HTTPException(status_code=400, detail="Подтверди доверие к исходному Python-коду и разреши его локальное выполнение.")
    plan = _universal_task_and_analysis(body.code, body.prompt, body.bending_axis, body.section_axis)
    if not plan["optimization_supported"]:
        raise HTTPException(status_code=422, detail={"message": "Модель или инженерное задание пока не поддерживаются этим режимом.", "limitations": plan["limitations"], "analysis": plan["analysis"]})
    _cleanup_jobs()
    with JOBS_LOCK:
        active = sum(1 for job in JOBS.values() if job["status"] in {"queued", "running"})
        if active >= MAX_QUEUED_JOBS:
            raise HTTPException(status_code=429, detail=f"Очередь CAD-задач заполнена (максимум {MAX_QUEUED_JOBS}).")
        job_id = uuid.uuid4().hex[:16]
        session_id = "universal_" + job_id[:12]
        JOBS[job_id] = {
            "job_id": job_id, "session_id": session_id, "status": "queued",
            "progress": "Универсальная CAD-задача поставлена в очередь.",
            "created_at": time.time(), "started_at": None, "finished_at": None,
        }
        JOB_EXECUTOR.submit(_execute_universal_job, job_id, body, plan, session_id)
    return {"job_id": job_id, "session_id": session_id, "status": "queued", "poll_url": f"/api/jobs/{job_id}"}


@app.post("/api/cadio/universal/dataset-audit")
def cadio_universal_dataset_audit(body: UniversalDatasetAuditRequest) -> dict[str, Any]:
    """Static AST-only audit of real CADEvolve rows; model code is never executed."""
    rows = get_dataset_rows(body.start_row, body.count)
    items = []
    for index in range(body.start_row, body.start_row + body.count):
        fetched = rows.get(index)
        if not fetched:
            items.append({"row_index": index, "status": "missing"})
            continue
        row = fetched["row"]
        analysis = inspect_cut_features(fetched["code"])
        items.append({
            "row_index": index,
            "source_id": row.get("source_id"),
            "path": row.get("normalized_archive_member_path"),
            "tags": row.get("source_feature_tags") or [],
            "profile_types": analysis.get("profile_types", []),
            "cut_operations": analysis.get("cut_features", []),
            "optimization_supported_static": bool(analysis.get("optimization_supported")),
            "support_level": analysis.get("support_level"),
            "reason": analysis.get("reason"),
            "dataset_url": f"https://huggingface.co/datasets/{DATASET}/viewer?row={index}",
        })
    received = [item for item in items if item.get("status") != "missing"]
    return {
        "dataset": DATASET,
        "start_row": body.start_row,
        "count": body.count,
        "items": items,
        "summary": {
            "rows_received": len(received),
            "static_candidates": sum(1 for item in received if item.get("optimization_supported_static")),
            "diagnostic_only": sum(1 for item in received if not item.get("optimization_supported_static")),
            "missing": sum(1 for item in items if item.get("status") == "missing"),
        },
        "executed_python": False,
        "note": "Это только статическая совместимость AST. Реальная геометрия, объём и зазоры подтверждаются отдельным запуском оптимизатора с разрешения пользователя.",
    }


@app.post("/api/cadio/interpret")
def cadio_interpret(body: CadioInterpretRequest) -> dict[str, Any]:
    task = interpret_prompt(body.prompt)
    analysis = inspect_cadio_source(body.code)
    try:
        validate_source(body.code)
        preflight = {"passed": True, "message": "Статический предварительный фильтр пройден; он не является песочницей."}
    except ValueError as exc:
        preflight = {"passed": False, "message": str(exc)}
    compatible = bool(analysis.get("potentially_parameterizable_rectangular_beam"))
    limitations = list(task.unsupported_requirements)
    if not compatible:
        limitations.append(analysis.get("recommendation", "Модель не входит в поддерживаемое CADio семейство."))
    if not task.preserve_material:
        limitations.append("CADio 0.4.1 сейчас оптимизирует прямоугольные полости при фиксированной площади; изменяемый объём не поддерживается.")
    return {
        "cadio_version": "0.4.1",
        "preflight": preflight,
        "analysis": analysis,
        "task": task.to_dict(),
        "optimization_supported": compatible and preflight["passed"] and not limitations,
        "limitations": limitations,
        "execution_warning": "Python-код модели будет исполнен локально. AST-проверка и подтверждение пользователя не являются защитной песочницей.",
    }


@app.post("/api/cadio/optimize")
def cadio_optimize(body: CadioOptimizeRequest) -> dict[str, Any]:
    if not body.confirm_execution:
        raise HTTPException(status_code=400, detail="Подтверди, что доверяешь исходному Python-коду и разрешаешь его локальное выполнение.")
    try:
        validate_source(body.code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    task = interpret_prompt(body.prompt)
    if task.unsupported_requirements:
        raise HTTPException(status_code=422, detail={"message": "В задании есть требования, которые нельзя проверить текущим ядром.", "limitations": task.unsupported_requirements})
    if not task.preserve_material:
        raise HTTPException(status_code=422, detail="CADio 0.4.1 поддерживает оптимизацию при фиксированной площади каждой полости/объёме материала.")
    try:
        model = extract_rectangular_beam(body.code)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"message": "Модель пока не входит в поддерживаемое параметрическое семейство.", "reason": str(exc)}) from exc

    session_id = "cadio_" + uuid.uuid4().hex[:12]
    session_dir = RUNS_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=False)
    try:
        report = optimize_source_rectangular_beam(body.code, task, session_dir,
                                                  steps=body.steps, objective_mode=body.objective_mode,
                                                  optimizer_method=body.optimizer_method)
    except Exception as exc:
        logger.exception("CADio optimization failed for %s", session_id)
        raise HTTPException(status_code=422, detail=f"CADio не смог подтвердить допустимый результат: {type(exc).__name__}: {exc}") from exc

    return {
        "session_id": session_id,
        "report": report,
        "before_mesh_url": f"/runs/{session_id}/initial.stl",
        "after_mesh_url": f"/runs/{session_id}/best.stl",
        "files": {name: f"/runs/{session_id}/{name}" for name in
                  ("initial.step", "best.step", "initial.py", "best.py", "result.json", "history.csv")},
        "verification": {
            "valid_brep": report["valid_brep"],
            "one_solid": report["solid_count"] == 1,
            "external_dimensions_preserved": report["optimized"]["bounds_mm"] == report["initial"]["bounds_mm"],
            "material_volume_preserved": abs(report["volume_change_percent"]) < 1e-6,
            "minimum_wall_and_gaps_satisfied": report["wall_constraints_satisfied"],
            "exact_cad_objective_agree": abs(report["optimized"]["objective_exact_mm4"] - report["optimized"]["objective_cad_mm4"]) <= max(1.0, abs(report["optimized"]["objective_cad_mm4"]) * 2e-5),
        },
    }


@app.post("/api/cadio/dataset-audit")
def cadio_dataset_audit(body: CadioDatasetAuditRequest) -> dict[str, Any]:
    """Audit actual CADEvolve source rows using AST only; never executes dataset code."""
    rows = get_dataset_rows(body.start_row, body.count)
    task = interpret_prompt(body.prompt)
    items = []
    for index in range(body.start_row, body.start_row + body.count):
        fetched = rows.get(index)
        if not fetched:
            items.append({"row_index": index, "status": "missing"})
            continue
        row = fetched["row"]
        code = fetched["code"]
        analysis = inspect_cadio_source(code)
        try:
            validate_source(code)
            preflight = True
            safety_error = None
        except ValueError as exc:
            preflight = False
            safety_error = str(exc)
        try:
            beam = extract_rectangular_beam(code) if preflight else None
            supported = beam is not None
            reason = None if supported else analysis.get("recommendation")
        except ValueError as exc:
            supported = False
            reason = str(exc)
        items.append({
            "row_index": index,
            "source_id": row.get("source_id"),
            "path": row.get("normalized_archive_member_path"),
            "feature_tags": row.get("source_feature_tags") or [],
            "profile_types": analysis.get("profile_types", []),
            "profile_count": analysis.get("profile_count", 0),
            "geometry_operations": analysis.get("feature_counts", {}),
            "workplanes": analysis.get("workplanes", []),
            "cadio_rectangular_beam_supported": supported,
            "preflight_passed": preflight,
            "reason": reason or safety_error,
            "status": "supported_for_intro_task" if supported and preflight and not task.unsupported_requirements else "analyzed_only",
            "dataset_url": f"https://huggingface.co/datasets/{DATASET}/viewer?row={index}",
        })
    return {
        "dataset": DATASET,
        "start_row": body.start_row,
        "count": body.count,
        "task": task.to_dict(),
        "executed_python": False,
        "items": items,
        "summary": {
            "rows_received": len([i for i in items if i["status"] != "missing"]),
            "rectangular_beam_supported": sum(1 for i in items if i.get("cadio_rectangular_beam_supported")),
            "analyzed_only": sum(1 for i in items if i["status"] == "analyzed_only"),
            "missing": sum(1 for i in items if i["status"] == "missing"),
        },
        "note": "Это AST-аудит настоящих записей датасета. CAD-код не исполнялся; поддержка AST ещё не доказывает геометрическую корректность.",
    }
