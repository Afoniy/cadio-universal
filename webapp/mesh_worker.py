from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import cadquery as cq
import numpy as np
from cadquery import exporters

try:
    from .compatibility import validate_source
except ImportError:  # Executed as a standalone worker script by the web server.
    from compatibility import validate_source


def _as_finite(value: float, label: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"Метрика {label} не является конечным числом.")
    return number


def main() -> int:
    if len(sys.argv) != 3:
        print("Usage: mesh_worker.py input_model.py output.stl", file=sys.stderr)
        return 2

    code_path = Path(sys.argv[1]).resolve()
    stl_path = Path(sys.argv[2]).resolve()
    if code_path.suffix.lower() != ".py" or stl_path.suffix.lower() != ".stl":
        raise ValueError("Worker принимает только входной .py и выходной .stl.")
    source = code_path.read_text(encoding="utf-8-sig")
    validate_source(source)

    namespace = {"cq": cq, "math": math, "np": np}
    exec(compile(source, str(code_path), "exec"), namespace, namespace)

    obj = next((namespace.get(name) for name in ("result", "part", "model") if namespace.get(name) is not None), None)
    if obj is None:
        raise ValueError("В коде не найдена переменная result, part или model.")
    if isinstance(obj, cq.Workplane):
        values = obj.vals()
        if len(values) != 1:
            raise ValueError(f"Ожидался один объект Workplane, получено: {len(values)}.")
        obj = values[0]
    if not isinstance(obj, cq.Shape):
        raise TypeError("Результат модели не является cq.Shape или cq.Workplane.")
    if not obj.isValid():
        raise ValueError("CadQuery построил невалидную геометрию.")

    solids = obj.Solids()
    if len(solids) != 1:
        raise ValueError(f"Ожидалось одно твердое тело, получено: {len(solids)}.")
    volume = _as_finite(obj.Volume(), "volume_mm3")
    surface_area = _as_finite(obj.Area(), "surface_area_mm2")
    if volume <= 0 or surface_area <= 0:
        raise ValueError("Объём и площадь поверхности должны быть положительными.")

    bb = obj.BoundingBox()
    bounds = {
        "x": _as_finite(bb.xlen, "bounds.x"),
        "y": _as_finite(bb.ylen, "bounds.y"),
        "z": _as_finite(bb.zlen, "bounds.z"),
    }
    if min(bounds.values()) <= 0 or max(bounds.values()) > 1_000_000:
        raise ValueError(f"Подозрительные или вырожденные габариты модели: {bounds}.")

    stl_path.parent.mkdir(parents=True, exist_ok=True)
    exporters.export(obj, str(stl_path), exportType="STL", tolerance=0.12, angularTolerance=0.12)
    if not stl_path.exists() or stl_path.stat().st_size < 84:
        raise RuntimeError("CadQuery не создал корректный STL-файл.")

    payload = {
        "valid": bool(obj.isValid()),
        "solids": len(solids),
        "faces": len(obj.Faces()),
        "edges": len(obj.Edges()),
        "vertices": len(obj.Vertices()),
        "volume_mm3": round(volume, 4),
        "surface_area_mm2": round(surface_area, 4),
        "bounds_mm": {axis: round(size, 4) for axis, size in bounds.items()},
        "stl_bytes": stl_path.stat().st_size,
        "stl_tolerance_mm": 0.12,
        "stl_angular_tolerance": 0.12,
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
