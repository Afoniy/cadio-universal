"""CADio next-generation optimization contracts.

This package defines technology-neutral task and optimization interfaces.
It does not replace the proven CADio Universal cut-feature implementation.
"""
from .task_spec import TaskSpec, ObjectiveSpec, DesignVariableSpec, ConstraintSpec
from .problem import OptimizationProblem, OptimizationResult, Evaluation
from .cadquery_evaluator import CadQuerySectionEvaluator, design_variables_for_features

__all__ = [
    "TaskSpec", "ObjectiveSpec", "DesignVariableSpec", "ConstraintSpec",
    "OptimizationProblem", "OptimizationResult", "Evaluation",
    "CadQuerySectionEvaluator", "design_variables_for_features",
]
