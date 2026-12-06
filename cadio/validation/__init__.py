"""CADio geometry validation and experimental 3D thickness diagnostics."""
from .model import ValidationCheckResult, ValidationReport, ValidationStatus
from .pipeline import GeometryValidationPipeline, ValidationCheck, aggregate_status
from .checks import (
    bbox_preservation_check,
    brep_integrity_check,
    make_basic_cadquery_pipeline,
    sampled_clearance_check,
    thickness_report_check,
    volume_preservation_check,
)
from .thickness3d import (
    MeshThicknessAnalyzer,
    SurfaceMesh,
    ThicknessOptions,
    ThicknessReport,
    ThicknessSample,
    analyze_cadquery_shape,
)
from .nextgen_bridge import ValidationAwareEvaluator, attach_validation_report

__all__ = [
    "ValidationCheckResult", "ValidationReport", "ValidationStatus",
    "GeometryValidationPipeline", "ValidationCheck", "aggregate_status",
    "bbox_preservation_check", "brep_integrity_check", "make_basic_cadquery_pipeline",
    "sampled_clearance_check", "thickness_report_check", "volume_preservation_check",
    "MeshThicknessAnalyzer", "SurfaceMesh", "ThicknessOptions", "ThicknessReport",
    "ThicknessSample", "analyze_cadquery_shape",
    "ValidationAwareEvaluator", "attach_validation_report",
]
