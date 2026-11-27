# -*- coding: utf-8 -*-
"""Optional local FastAPI adapter for CadQuery Optimization Agent.

Run only on localhost with a directory containing trusted model scripts:
    CADQUERY_AGENT_INPUT_DIR=./models CADQUERY_AGENT_OUTPUT_DIR=./runs \\
        uvicorn cadquery_agent_api:app --host 127.0.0.1 --port 8000

The endpoint accepts a model filename relative to CADQUERY_AGENT_INPUT_DIR.
The source is executed by Python exec() and must be trusted.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from cadquery_agent import AgentRequest, run_agent

try:
    from fastapi import FastAPI, HTTPException
except ImportError as exc:  # pragma: no cover - exercised only without optional extra
    raise RuntimeError("Установите API-зависимости: pip install fastapi uvicorn") from exc


INPUT_ROOT = Path(os.getenv("CADQUERY_AGENT_INPUT_DIR", "./models")).expanduser().resolve()
OUTPUT_ROOT = Path(os.getenv("CADQUERY_AGENT_OUTPUT_DIR", "./cadquery_agent_runs")).expanduser().resolve()

app = FastAPI(
    title="CadQuery Optimization Agent",
    version="1.0.0",
    description="Локальный API для анализа и оптимизации доверенных CadQuery-моделей.",
)


class OptimizePayload(BaseModel):
    model_file: str = Field(..., description="Имя .py-файла внутри CADQUERY_AGENT_INPUT_DIR")
    goal: str = "Максимизировать момент инерции по оси X"
    bending_axis: Optional[str] = None
    min_wall_mm: Optional[float] = Field(None, gt=0)
    min_hole_size_mm: float = Field(2.0, gt=0)
    preserve_area: bool = True
    optimizer: str = "auto"
    steps: int = Field(200, ge=1, le=5000)
    restarts: int = Field(2, ge=0, le=20)
    seed: int = 42
    patience: int = Field(35, ge=1)
    save_stl: bool = True


@app.get("/health")
def health():
    return {
        "status": "ok",
        "agent": "CadQuery Optimization Agent",
        "input_root": str(INPUT_ROOT),
        "output_root": str(OUTPUT_ROOT),
    }


@app.post("/agent/run")
def optimize(payload: OptimizePayload):
    # Accept a filename/path only within the configured input root.
    candidate = (INPUT_ROOT / payload.model_file).resolve()
    try:
        candidate.relative_to(INPUT_ROOT)
    except ValueError:
        raise HTTPException(status_code=400, detail="Путь модели выходит за пределы INPUT_DIR.")
    if not candidate.is_file() or candidate.suffix.lower() != ".py":
        raise HTTPException(status_code=404, detail=".py-модель не найдена в INPUT_DIR.")

    request = AgentRequest(
        model_path=str(candidate),
        output_root=str(OUTPUT_ROOT),
        goal=payload.goal,
        bending_axis=payload.bending_axis,
        min_wall_mm=payload.min_wall_mm,
        min_hole_size_mm=payload.min_hole_size_mm,
        preserve_area=payload.preserve_area,
        optimizer=payload.optimizer,
        steps=payload.steps,
        restarts=payload.restarts,
        seed=payload.seed,
        patience=payload.patience,
        save_stl=payload.save_stl,
    )
    result = run_agent(request)
    if result["status"] != "success":
        raise HTTPException(status_code=422, detail=result)
    return result


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("cadquery_agent_api:app", host="127.0.0.1", port=8000, reload=False)
