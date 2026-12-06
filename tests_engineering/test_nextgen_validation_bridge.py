import sys
import types
import unittest
from unittest.mock import patch

from cadio.validation import (
    GeometryValidationPipeline, ValidationAwareEvaluator,
    ValidationCheck, ValidationCheckResult, ValidationStatus,
)


class NextGenValidationBridgeTests(unittest.TestCase):
    @staticmethod
    def _invoke(wrapped, design):
        # The isolated upgrade-package tests use a small Evaluation stand-in.
        # In a CADio checkout the real cadio.nextgen.problem.Evaluation is used.
        nextgen = types.ModuleType("cadio.nextgen")
        nextgen.__path__ = []
        problem = types.ModuleType("cadio.nextgen.problem")

        class Evaluation:
            def __init__(self, metrics, constraints=None, valid=True, diagnostics=None):
                self.metrics = dict(metrics)
                self.constraints = dict(constraints or {})
                self.valid = bool(valid)
                self.diagnostics = dict(diagnostics or {})

        problem.Evaluation = Evaluation
        with patch.dict(sys.modules, {
            "cadio.nextgen": nextgen,
            "cadio.nextgen.problem": problem,
        }):
            return wrapped(design)

    def _passed_report(self):
        return GeometryValidationPipeline([
            ValidationCheck("brep", lambda _: ValidationCheckResult(
                "brep", ValidationStatus.PASSED, "valid")),
        ]).run({})

    def _inconclusive_report(self):
        return GeometryValidationPipeline([
            ValidationCheck("wall", lambda _: ValidationCheckResult(
                "wall", ValidationStatus.INCONCLUSIVE, "coverage incomplete")),
        ]).run({})

    def test_passed_report_preserves_evaluation(self):
        raw = {"metrics": {"score": 2.0}, "constraints": {}, "valid": True, "diagnostics": {}}
        wrapped = ValidationAwareEvaluator(
            lambda design: raw,
            lambda design, raw: self._passed_report(),
        )
        result = self._invoke(wrapped, {"x": 2.0})
        self.assertTrue(result.valid)
        self.assertEqual(result.metrics["score"], 2.0)
        self.assertEqual(result.diagnostics["geometry_validation_status"], "passed")

    def test_inconclusive_is_fail_closed_by_default(self):
        raw = {"metrics": {"score": 1.0}, "constraints": {}, "valid": True, "diagnostics": {}}
        wrapped = ValidationAwareEvaluator(
            lambda _: raw,
            lambda design, raw: self._inconclusive_report(),
        )
        self.assertFalse(self._invoke(wrapped, {"x": 0.0}).valid)

    def test_advisory_inconclusive_can_be_non_gating(self):
        raw = {"metrics": {"score": 1.0}, "constraints": {}, "valid": True, "diagnostics": {}}
        wrapped = ValidationAwareEvaluator(
            lambda _: raw,
            lambda design, raw: self._inconclusive_report(),
            reject_inconclusive=False,
        )
        self.assertTrue(self._invoke(wrapped, {"x": 0.0}).valid)

    def test_failed_report_always_rejects(self):
        failed = GeometryValidationPipeline([
            ValidationCheck("wall", lambda _: ValidationCheckResult(
                "wall", ValidationStatus.FAILED, "below minimum")),
        ]).run({})
        raw = {"metrics": {"score": 1.0}, "constraints": {}, "valid": True, "diagnostics": {}}
        wrapped = ValidationAwareEvaluator(
            lambda _: raw,
            lambda design, raw: failed,
            reject_inconclusive=False,
        )
        self.assertFalse(self._invoke(wrapped, {"x": 0.0}).valid)


if __name__ == "__main__":
    unittest.main()
