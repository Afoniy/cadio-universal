from __future__ import annotations

import contextlib
import io
import json
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cadquery as cq

from OCP.BRepCheck import BRepCheck_Analyzer


@dataclass
class RuntimeCapture:
    objects: list[Any] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def show_object(self, obj, name=None, options=None, **kwargs):
        self.objects.append(obj)
        self.names.append(str(name or f"object_{len(self.objects)}"))

    def build_object(self, obj, name=None, **kwargs):
        self.show_object(obj, name=name, **kwargs)

    def debug(self, obj, **kwargs):
        self.show_object(obj, name="debug")

    def as_preview_shape(self):
        shapes = []
        for obj in self.objects:
            shape = _object_to_shape(obj)
            if shape is not None:
                shapes.append(shape)

        if not shapes:
            return None
        if len(shapes) == 1:
            return shapes[0]
        return cq.Compound.makeCompound(shapes)


def _is_assembly(obj):
    return isinstance(obj, cq.Assembly)


def _is_workplane(obj):
    return isinstance(obj, cq.Workplane)


def _is_cq_shape(obj):
    return isinstance(obj, cq.Shape)


def _object_to_shape(obj):
    if obj is None:
        return None

    if _is_cq_shape(obj):
        return obj

    if _is_workplane(obj):
        try:
            values = obj.vals()
            if not values:
                return None
            if len(values) == 1:
                return _object_to_shape(values[0])
            shapes = [_object_to_shape(value) for value in values]
            shapes = [shape for shape in shapes if shape is not None]
            if not shapes:
                return None
            return cq.Compound.makeCompound(shapes)
        except Exception:
            try:
                return _object_to_shape(obj.val())
            except Exception:
                return None

    if _is_assembly(obj):
        try:
            return obj.toCompound()
        except Exception:
            return None

    if isinstance(obj, (list, tuple)):
        shapes = []
        for item in obj:
            shape = _object_to_shape(item)
            if shape is not None:
                shapes.append(shape)
        if shapes:
            return cq.Compound.makeCompound(shapes)

    return None


def inspect_geometry(obj):
    shape = _object_to_shape(obj)

    if shape is None:
        return {
            "recognized": False,
            "valid_brep": False,
            "solid_count": 0,
            "volume": None,
            "bbox": None,
            "object_type": type(obj).__name__ if obj is not None else "None",
        }

    try:
        valid = bool(BRepCheck_Analyzer(shape.wrapped).IsValid())
    except Exception:
        valid = False

    try:
        solids = list(shape.Solids())
    except Exception:
        solids = []

    try:
        volume = float(shape.Volume())
    except Exception:
        volume = None

    try:
        box = shape.BoundingBox()
        bbox = {
            "xmin": float(box.xmin),
            "xmax": float(box.xmax),
            "ymin": float(box.ymin),
            "ymax": float(box.ymax),
            "zmin": float(box.zmin),
            "zmax": float(box.zmax),
            "xlen": float(box.xlen),
            "ylen": float(box.ylen),
            "zlen": float(box.zlen),
        }
    except Exception:
        bbox = None

    return {
        "recognized": True,
        "valid_brep": valid,
        "solid_count": len(solids),
        "volume": volume,
        "bbox": bbox,
        "object_type": type(obj).__name__,
    }


def execute_in_namespace(
    source: str,
    filename: str = "<cadquery_model>",
    extra_namespace: dict | None = None,
    timeout: float | None = None,
):
    """
    Execute CadQuery source in a normal Python namespace.

    WARNING:
    This is not a security sandbox. Only execute trusted CAD source.
    The timeout argument is reserved for integration with an external
    process supervisor; it does not interrupt Python execution here.
    """
    capture = RuntimeCapture()

    namespace = {
        "__name__": "__cadio_model__",
        "__file__": filename,
        "cq": cq,
        "cadquery": cq,
        "show_object": capture.show_object,
        "build_object": capture.build_object,
        "debug": capture.debug,
    }

    if extra_namespace:
        namespace.update(extra_namespace)

    stdout_buffer = io.StringIO()
    stderr_buffer = io.StringIO()

    execution_ok = False
    execution_error = None

    try:
        compiled = compile(source, filename, "exec")

        with contextlib.redirect_stdout(stdout_buffer):
            with contextlib.redirect_stderr(stderr_buffer):
                exec(compiled, namespace, namespace)

        execution_ok = True

    except Exception:
        execution_error = traceback.format_exc()

    # Prefer an explicit final result over intermediate show_object calls.
    final_obj = None

    for key in ("result", "part", "model", "solid", "assembly"):
        if key in namespace:
            candidate = namespace[key]
            if _object_to_shape(candidate) is not None:
                final_obj = candidate
                break

    if final_obj is None:
        final_obj = capture.as_preview_shape()

    geometry = inspect_geometry(final_obj)

    report = {
        "execution_ok": execution_ok,
        "execution_error": execution_error,
        "geometry": geometry,
        "captured_objects": len(capture.objects),
        "captured_names": capture.names,
        "stdout": stdout_buffer.getvalue(),
        "stderr": stderr_buffer.getvalue(),
        "namespace_keys": sorted(
            key for key in namespace.keys()
            if not key.startswith("__")
        ),
    }

    return {
        "report": report,
        "object": final_obj,
        "shape": _object_to_shape(final_obj),
        "namespace": namespace,
    }


def execute_file(path: str | Path, extra_namespace=None):
    path = Path(path).resolve()
    source = path.read_text(encoding="utf-8")
    return execute_in_namespace(
        source,
        filename=str(path),
        extra_namespace=extra_namespace,
    )


def export_shape(shape, output_dir: str | Path, prefix="model"):
    shape = _object_to_shape(shape)

    if shape is None:
        raise ValueError("No CadQuery shape to export")

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    step_path = output_dir / f"{prefix}.step"
    stl_path = output_dir / f"{prefix}.stl"

    cq.exporters.export(shape, str(step_path))
    cq.exporters.export(shape, str(stl_path))

    return {
        "step": str(step_path),
        "stl": str(stl_path),
    }


def inspect_cqgi_parameters(source: str):
    """
    Best-effort CQGI inspection.
    This does not claim to discover every Python variable or parameter.
    """
    try:
        from cadquery import cqgi

        model = cqgi.parse(source)
        parameters = []

        for name, value in getattr(model, "variables", {}).items():
            parameters.append({
                "name": str(name),
                "value": repr(value),
            })

        return {
            "available": True,
            "parameters": parameters,
            "count": len(parameters),
            "warning": (
                "CQGI exposes only parameters recognized by its parser; "
                "this is not complete Python dependency analysis."
            ),
        }

    except Exception as exc:
        return {
            "available": False,
            "parameters": [],
            "count": 0,
            "error": str(exc),
        }


def runtime_info():
    return {
        "runtime": "CADio Native Runtime",
        "cadquery_version": getattr(cq, "__version__", "unknown"),
        "supports": [
            "native CadQuery execution",
            "OpenCascade B-Rep validation",
            "Workplane",
            "Shape",
            "Assembly",
            "multiple solids",
            "STEP export",
            "STL export",
            "CQGI best-effort parameter inspection",
        ],
        "security": (
            "Trusted source only. Python exec is not a security sandbox."
        ),
    }


def main():
    print(json.dumps(runtime_info(), indent=2))


if __name__ == "__main__":
    main()
