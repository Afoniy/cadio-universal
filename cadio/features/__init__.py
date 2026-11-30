"""Feature-family adapter contracts for CADio NextGen."""

from .registry import FeatureAdapter, FeatureRegistry, feature_registry
from .universal_cut import UniversalCutFeatureAdapter, register_universal_cut_adapter

__all__ = [
    "FeatureAdapter",
    "FeatureRegistry",
    "feature_registry",
    "UniversalCutFeatureAdapter",
    "register_universal_cut_adapter",
]
