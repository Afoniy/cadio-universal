import json
import unittest

from cadio.validation import (
    GeometryValidationPipeline,
    ValidationCheck,
    ValidationCheckResult,
    ValidationStatus,
    sampled_clearance_check,
)


class GeometryValidationPipelineTests(unittest.TestCase):
    def test_failed_dominates_inconclusive(self):
        pipeline = GeometryValidationPipeline([
            ValidationCheck("unknown", lambda _: ValidationCheckResult(
                "unknown", ValidationStatus.INCONCLUSIVE, "not measured")),
            ValidationCheck("wall", lambda _: ValidationCheckResult(
                "wall", ValidationStatus.FAILED, "too thin")),
        ])
        report = pipeline.run({})
        self.assertEqual(report.status, ValidationStatus.FAILED)
        self.assertEqual(report.failed_count, 1)
        self.assertEqual(report.inconclusive_count, 1)

    def test_exception_is_inconclusive_not_passed(self):
        pipeline = GeometryValidationPipeline([
            ValidationCheck("explodes", lambda _: 1 / 0),
        ])
        report = pipeline.run({})
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.checks[0].details["reason"], "check_exception")

    def test_missing_expected_check_is_inconclusive(self):
        report = GeometryValidationPipeline().run({}, expected_check_names=("brep",))
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.checks[0].name, "brep")


    def test_pipeline_includes_experimental_3d_wall_report_as_inconclusive(self):
        from cadio.validation import make_basic_cadquery_pipeline
        from types import SimpleNamespace

        report = SimpleNamespace(
            status=ValidationStatus.INCONCLUSIVE,
            minimum_sampled_mm=2.0,
            minimum_required_mm=1.5,
            sample_count=100,
            ray_hit_count=100,
            no_hit_count=0,
            sample_coverage=1.0,
            warnings=("not globally certified",),
        )
        pipeline = make_basic_cadquery_pipeline(require_3d_thickness=True)
        result = pipeline.run({"shape": object(), "thickness_report": report})
        self.assertEqual(result.status, ValidationStatus.INCONCLUSIVE)
        thickness = next(item for item in result.checks if item.name == "wall_thickness_3d")
        self.assertEqual(thickness.status, ValidationStatus.INCONCLUSIVE)

    def test_duplicate_check_is_rejected(self):
        check = ValidationCheck("same", lambda _: ValidationCheckResult(
            "same", ValidationStatus.PASSED, "ok"))
        pipeline = GeometryValidationPipeline([check])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            pipeline.add_check(check)

    def test_report_is_json_serializable(self):
        report = GeometryValidationPipeline([
            ValidationCheck("ok", lambda _: ValidationCheckResult(
                "ok", ValidationStatus.PASSED, "ok", metrics={"a": 2.0}))
        ]).run({}, metadata={"source": "unit-test"})
        encoded = json.dumps(report.to_dict(), allow_nan=False)
        self.assertIn('"status": "passed"', encoded)

    def test_sampled_clearance_requires_full_coverage(self):
        partial = sampled_clearance_check(
            [2.0, 2.1], minimum_mm=1.5, expected_samples=3)
        complete = sampled_clearance_check(
            [2.0, 2.1, 1.8], minimum_mm=1.5, expected_samples=3)
        failed = sampled_clearance_check(
            [2.0, 1.2, 1.8], minimum_mm=1.5, expected_samples=3)
        unknown = sampled_clearance_check(
            None, minimum_mm=1.5, expected_samples=3)
        self.assertEqual(partial.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(complete.status, ValidationStatus.PASSED)
        self.assertEqual(failed.status, ValidationStatus.FAILED)
        self.assertEqual(unknown.status, ValidationStatus.INCONCLUSIVE)


    def test_basic_pipeline_does_not_certify_legacy_scalar_clearance(self):
        from cadio.validation import make_basic_cadquery_pipeline

        class BB:
            xmin, xmax = -5.0, 5.0
            ymin, ymax = -4.0, 4.0
            zmin, zmax = -3.0, 3.0

        class Shape:
            def isValid(self):
                return True
            def Solids(self):
                return [object()]
            def Volume(self):
                return 100.0
            def BoundingBox(self):
                return BB()

        baseline = Shape()
        pipeline = make_basic_cadquery_pipeline(
            baseline_shape=baseline,
            preserve_volume=True,
            minimum_sampled_clearance_mm=2.0,
            expected_clearance_samples=3,
        )
        report = pipeline.run({"shape": Shape(), "min_clearance_mm": 4.0})
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        clearance = next(item for item in report.checks if item.name == "sampled_clearance")
        self.assertEqual(clearance.status, ValidationStatus.INCONCLUSIVE)

    def test_fake_cadquery_integrity_and_contract_checks(self):
        from cadio.validation.checks import (
            bbox_preservation_check, brep_integrity_check, volume_preservation_check,
        )

        class BB:
            xmin, xmax = -5.0, 5.0
            ymin, ymax = -4.0, 4.0
            zmin, zmax = -3.0, 3.0

        class Shape:
            def isValid(self):
                return True
            def Solids(self):
                return [object()]
            def Volume(self):
                return 100.0
            def BoundingBox(self):
                return BB()

        a, b = Shape(), Shape()
        self.assertEqual(brep_integrity_check(a).status, ValidationStatus.PASSED)
        self.assertEqual(volume_preservation_check(a, b).status, ValidationStatus.PASSED)
        self.assertEqual(bbox_preservation_check(a, b).status, ValidationStatus.PASSED)


if __name__ == "__main__":
    unittest.main()
