import json
import unittest

from cadio.validation import (
    GeometryValidationPipeline, ValidationCheck, ValidationCheckResult,
    ValidationReport, ValidationStatus, SurfaceMesh, ThicknessOptions,
)
from cadio.validation.legacy_integration import (
    SectionMeasurement, append_validation_check, build_candidate_validation_report,
    measure_sections_detailed, saved_best_rebuild_check,
)


class ValidationPolicyUpgradeTests(unittest.TestCase):
    def test_inconsistent_report_status_is_rejected(self):
        check = ValidationCheckResult("wall", ValidationStatus.FAILED, "too thin")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            ValidationReport(ValidationStatus.PASSED, (check,))

    def test_pipeline_exception_is_inconclusive_not_passed(self):
        def raising_check(_context):
            raise RuntimeError("synthetic validation error")
        report = GeometryValidationPipeline([
            ValidationCheck("exploded", raising_check),
        ]).run({})
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.candidate_status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.checks[0].details["reason"], "check_exception")

    def test_missing_expected_check_is_inconclusive(self):
        report = GeometryValidationPipeline([]).run({}, expected_check_names=("brep_integrity",))
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.candidate_status, ValidationStatus.INCONCLUSIVE)
        self.assertTrue(report.checks[0].required)

    def test_failed_has_priority_over_inconclusive(self):
        report = GeometryValidationPipeline([
            ValidationCheck("unknown", lambda _: ValidationCheckResult("unknown", ValidationStatus.INCONCLUSIVE, "no evidence")),
            ValidationCheck("bad", lambda _: ValidationCheckResult("bad", ValidationStatus.FAILED, "confirmed violation")),
        ]).run({})
        self.assertEqual(report.status, ValidationStatus.FAILED)
        self.assertEqual(report.candidate_status, ValidationStatus.FAILED)

    def test_json_serialization_replaces_nan_and_infinity(self):
        report = GeometryValidationPipeline([
            ValidationCheck("safe_json", lambda _: ValidationCheckResult(
                "safe_json", ValidationStatus.PASSED, "serializable",
                value=float("nan"), metrics={"positive_infinity": float("inf")},
            )),
        ]).run({})
        encoded = json.dumps(report.to_dict(), allow_nan=False)
        decoded = json.loads(encoded)
        self.assertIsNone(decoded["checks"][0]["value"])
        self.assertIsNone(decoded["checks"][0]["metrics"]["positive_infinity"])

    def test_diagnostic_inconclusive_does_not_gate_but_is_visible(self):
        pipeline = GeometryValidationPipeline([
            ValidationCheck("brep", lambda _: ValidationCheckResult("brep", ValidationStatus.PASSED, "valid")),
            ValidationCheck("mesh", lambda _: ValidationCheckResult("mesh", ValidationStatus.INCONCLUSIVE, "not certified"), required=False),
        ])
        report = pipeline.run({})
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.candidate_status, ValidationStatus.PASSED)
        json.dumps(report.to_dict(), allow_nan=False)

    def test_expected_check_is_mandatory_even_if_registered_as_diagnostic(self):
        report = GeometryValidationPipeline([
            ValidationCheck(
                "required_by_contract",
                lambda _: ValidationCheckResult("required_by_contract", ValidationStatus.INCONCLUSIVE, "missing coverage"),
                required=False,
            ),
        ]).run({}, expected_check_names=("required_by_contract",))
        check = report.checks[0]
        self.assertTrue(check.required)
        self.assertEqual(report.candidate_status, ValidationStatus.INCONCLUSIVE)

    def test_diagnostic_confirmed_failure_still_rejects_candidate(self):
        report = GeometryValidationPipeline([
            ValidationCheck("brep", lambda _: ValidationCheckResult("brep", ValidationStatus.PASSED, "valid")),
            ValidationCheck("mesh", lambda _: ValidationCheckResult("mesh", ValidationStatus.FAILED, "thin wall"), required=False),
        ]).run({})
        self.assertEqual(report.candidate_status, ValidationStatus.FAILED)

    def test_fractional_mesh_indices_rejected(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)]
        triangles = [(0.5, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3)]
        with self.assertRaisesRegex(ValueError, "integer"):
            SurfaceMesh(vertices, triangles)

    def test_boolean_mesh_indices_rejected(self):
        vertices = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)]
        triangles = [(False, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3)]
        with self.assertRaisesRegex(ValueError, "integer"):
            SurfaceMesh(vertices, triangles)

    def test_boolean_thickness_option_rejected(self):
        with self.assertRaises(ValueError):
            ThicknessOptions(max_samples=True)
        with self.assertRaises(ValueError):
            ThicknessOptions(mesh_deflection_mm=True)


class RealCadQueryValidationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import cadquery as cq
        except ImportError as exc:
            raise unittest.SkipTest(f"CadQuery unavailable: {exc}")
        cls.cq = cq

    def test_real_cadquery_non_solid_is_rejected_by_brep_gate(self):
        from cadio.validation.legacy_integration import build_brep_integrity_result
        face = self.cq.Workplane("XY").rect(20, 10).val()
        result = build_brep_integrity_result(face, expected_solids=1)
        self.assertEqual(result.status, ValidationStatus.FAILED)

    def test_real_brep_candidate_pipeline(self):
        from cadio.validation.legacy_integration import build_candidate_validation_report
        shape = self.cq.Workplane("XY").box(20, 10, 5).val()
        measurement = SectionMeasurement(
            inertia_mm4=100.0,
            objective_records=tuple({"station_fraction": x, "inertia_mm4": 100.0, "area_mm2": 10.0} for x in (0.12, 0.31, 0.5, 0.69, 0.88)),
            clearance_samples_mm=(2.0, 2.0, 2.0),
            station_records=(),
            objective_coverage={"requested": 5, "evaluated": 5, "missing": 0, "failed": 0, "coverage_ratio": 1.0},
            clearance_coverage={"requested": 3, "evaluated": 3, "missing": 0, "failed": 0, "coverage_ratio": 1.0},
            minimum_clearance_mm=2.0,
        )
        report = build_candidate_validation_report(
            shape, shape, measurement, expected_solids=1,
            max_relative_volume_change=5e-4, max_bbox_delta_mm=0.05,
            minimum_clearance_mm=1.5,
        )
        self.assertEqual(report.candidate_status, ValidationStatus.PASSED)

    def test_real_compound_with_multiple_solids_fails_single_solid_contract(self):
        from cadio.validation.legacy_integration import build_brep_integrity_result
        first = self.cq.Workplane("XY").box(10, 10, 10).val()
        second = self.cq.Workplane("XY").box(5, 5, 5).translate((20, 0, 0)).val()
        compound = self.cq.Compound.makeCompound([first, second])
        result = build_brep_integrity_result(compound, expected_solids=1)
        self.assertEqual(result.status, ValidationStatus.FAILED)
        self.assertEqual(result.value, 2)

    def test_real_volume_and_six_extrema_bbox_constraints_reject_changed_shape(self):
        from cadio.validation.legacy_integration import build_candidate_validation_report
        baseline = self.cq.Workplane("XY").box(20, 10, 5).val()
        candidate = self.cq.Workplane("XY").box(21, 10, 5).val()
        records = tuple({
            "station_fraction": fraction, "inertia_mm4": 100.0, "area_mm2": 10.0,
        } for fraction in (0.12, 0.31, 0.5, 0.69, 0.88))
        measurement = SectionMeasurement(
            inertia_mm4=100.0, objective_records=records,
            clearance_samples_mm=(2.0, 2.0, 2.0), station_records=(),
            objective_coverage={"requested": 5, "evaluated": 5, "missing": 0, "failed": 0, "coverage_ratio": 1.0},
            clearance_coverage={"requested": 3, "evaluated": 3, "missing": 0, "failed": 0, "coverage_ratio": 1.0},
            minimum_clearance_mm=2.0,
        )
        report = build_candidate_validation_report(
            candidate, baseline, measurement, expected_solids=1,
            max_relative_volume_change=1e-4, max_bbox_delta_mm=0.01,
            minimum_clearance_mm=1.5,
        )
        statuses = {item.name: item.status for item in report.checks}
        self.assertEqual(statuses["volume_preservation"], ValidationStatus.FAILED)
        self.assertEqual(statuses["bbox_preservation"], ValidationStatus.FAILED)
        self.assertEqual(report.candidate_status, ValidationStatus.FAILED)

    def test_clearance_sampling_is_advisory_when_minimum_wall_is_disabled(self):
        from cadio.validation.legacy_integration import build_candidate_validation_report
        shape = self.cq.Workplane("XY").box(20, 10, 5).val()
        records = tuple({
            "station_fraction": fraction, "inertia_mm4": 100.0, "area_mm2": 10.0,
        } for fraction in (0.12, 0.31, 0.5, 0.69, 0.88))
        measurement = SectionMeasurement(
            inertia_mm4=100.0, objective_records=records,
            clearance_samples_mm=(None, None, None), station_records=(),
            objective_coverage={"requested": 5, "evaluated": 5, "missing": 0, "failed": 0, "coverage_ratio": 1.0},
            clearance_coverage={"requested": 3, "evaluated": 0, "missing": 3, "failed": 0, "coverage_ratio": 0.0},
            minimum_clearance_mm=None,
        )
        report = build_candidate_validation_report(
            shape, shape, measurement, expected_solids=1,
            max_relative_volume_change=5e-4, max_bbox_delta_mm=0.05,
            minimum_clearance_mm=0.0,
        )
        statuses = {item.name: item.status for item in report.checks}
        self.assertEqual(statuses["sampled_clearance"], ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.candidate_status, ValidationStatus.PASSED)

    def test_real_cadquery_section_sampler_tracks_requested_stations(self):
        from cadio.universal import _classify_section_wires, AXIS_VECTOR, AXIS_INDEX
        shape = self.cq.Workplane("XY").box(20, 10, 5).val()
        measurement = measure_sections_detailed(
            shape, "Z", "X", stations=5, clearance_stations=5,
            classify_section_wires=_classify_section_wires,
            axis_vector=AXIS_VECTOR, axis_index=AXIS_INDEX,
        )
        self.assertEqual(measurement.objective_coverage["requested"], 5)
        self.assertEqual(measurement.objective_coverage["evaluated"], 5)
        self.assertEqual(measurement.objective_coverage["missing"], 0)
        self.assertIsNotNone(measurement.inertia_mm4)

    def test_real_cadquery_section_gap_is_reported_as_missing(self):
        from cadio.universal import _classify_section_wires, AXIS_VECTOR, AXIS_INDEX
        left = self.cq.Workplane("XY").box(20, 10, 2).translate((0, 0, -3)).val()
        right = self.cq.Workplane("XY").box(20, 10, 2).translate((0, 0, 3)).val()
        shape = self.cq.Compound.makeCompound([left, right])
        measurement = measure_sections_detailed(
            shape, "Z", "X", stations=5, clearance_stations=5,
            classify_section_wires=_classify_section_wires,
            axis_vector=AXIS_VECTOR, axis_index=AXIS_INDEX,
        )
        self.assertGreater(measurement.objective_coverage["missing"], 0)
        self.assertIsNone(measurement.inertia_mm4)
        report = build_candidate_validation_report(
            shape, shape, measurement, expected_solids=None,
            max_relative_volume_change=5e-4, max_bbox_delta_mm=0.05,
            minimum_clearance_mm=0.0,
        )
        self.assertEqual(report.candidate_status, ValidationStatus.INCONCLUSIVE)

    def test_station_measurement_exception_is_preserved_as_inconclusive_coverage(self):
        shape = self.cq.Workplane("XY").box(20, 10, 5).val()
        def raising_classifier(wires, *, measure_clearance, build_regions):
            raise RuntimeError("synthetic topology classification failure")
        measurement = measure_sections_detailed(
            shape, "Z", "X", stations=3, clearance_stations=3,
            classify_section_wires=raising_classifier,
            axis_vector={"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)},
            axis_index={"X": 1, "Y": 2, "Z": 3},
        )
        self.assertEqual(measurement.objective_coverage["evaluated"], 0)
        self.assertEqual(measurement.objective_coverage["measurement_errors"], 3)
        report = build_candidate_validation_report(
            shape, shape, measurement, expected_solids=1,
            max_relative_volume_change=5e-4, max_bbox_delta_mm=0.05,
            minimum_clearance_mm=1.0,
        )
        self.assertEqual(report.candidate_status, ValidationStatus.INCONCLUSIVE)
        objective = next(check for check in report.checks if check.name == "objective_coverage")
        self.assertIn("synthetic topology classification failure", str(objective.details))

    def test_boolean_clearance_is_not_coerced_to_one_millimetre(self):
        shape = self.cq.Workplane("XY").box(20, 10, 5).val()
        def boolean_clearance(wires, *, measure_clearance, build_regions):
            import cadquery as cq
            regions = [cq.Face.makeFromWires(wire) for wire in wires] if build_regions else []
            return regions, (True if measure_clearance else None)
        measurement = measure_sections_detailed(
            shape, "Z", "X", stations=3, clearance_stations=3,
            classify_section_wires=boolean_clearance,
            axis_vector={"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)},
            axis_index={"X": 1, "Y": 2, "Z": 3},
        )
        self.assertGreater(measurement.clearance_coverage["failed"], 0)
        report = build_candidate_validation_report(
            shape, shape, measurement, expected_solids=1,
            max_relative_volume_change=5e-4, max_bbox_delta_mm=0.05,
            minimum_clearance_mm=0.0,
        )
        self.assertEqual(report.candidate_status, ValidationStatus.FAILED)

    def test_non_numeric_clearance_is_reported_as_failed_sample(self):
        shape = self.cq.Workplane("XY").box(20, 10, 5).val()
        def invalid_clearance(wires, *, measure_clearance, build_regions):
            import cadquery as cq
            regions = [cq.Face.makeFromWires(wire) for wire in wires] if build_regions else []
            return regions, ("not-a-distance" if measure_clearance else None)
        measurement = measure_sections_detailed(
            shape, "Z", "X", stations=3, clearance_stations=3,
            classify_section_wires=invalid_clearance,
            axis_vector={"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)},
            axis_index={"X": 1, "Y": 2, "Z": 3},
        )
        self.assertGreater(measurement.clearance_coverage["failed"], 0)
        report = build_candidate_validation_report(
            shape, shape, measurement, expected_solids=1,
            max_relative_volume_change=5e-4, max_bbox_delta_mm=0.05,
            minimum_clearance_mm=0.0,
        )
        self.assertEqual(report.candidate_status, ValidationStatus.FAILED)

    def test_real_partial_pocket_has_incomplete_clearance_coverage(self):
        from cadio.universal import _classify_section_wires, AXIS_VECTOR, AXIS_INDEX
        base = self.cq.Workplane("XY").box(50, 40, 10)
        partial_tool = self.cq.Workplane("XY").circle(3).extrude(2)
        shape = base.cut(partial_tool).val()
        measurement = measure_sections_detailed(
            shape, "Z", "X", stations=5, clearance_stations=9,
            classify_section_wires=_classify_section_wires,
            axis_vector=AXIS_VECTOR, axis_index=AXIS_INDEX,
        )
        self.assertEqual(measurement.objective_coverage["evaluated"], 5)
        self.assertGreater(measurement.clearance_coverage["missing"], 0)
        report = build_candidate_validation_report(
            shape, shape, measurement, expected_solids=1,
            max_relative_volume_change=5e-4, max_bbox_delta_mm=0.05,
            minimum_clearance_mm=1.5,
        )
        self.assertEqual(report.candidate_status, ValidationStatus.INCONCLUSIVE)

    def test_real_legacy_optimizer_writes_validated_best_artifacts(self):
        import json
        import tempfile
        from pathlib import Path
        from cadio.universal import optimize_cut_features

        source = """import cadquery as cq
base = cq.Workplane(\"XY\").box(60, 40, 20)
tool = cq.Workplane(\"XY\").circle(5).extrude(21, both=True)
result = base.cut(tool)
"""
        with tempfile.TemporaryDirectory(prefix="cadio_validation_e2e_") as temp_dir:
            report = optimize_cut_features(
                source, temp_dir, bending_axis="X", section_axis="Z",
                min_wall_mm=2.0, steps=1, max_aspect_ratio=1.05,
                objective_stations=3, clearance_stations=3, restarts=1,
                optimize_sizes=False, seed=7,
            )
            output = Path(temp_dir)
            self.assertEqual(report["validation"]["candidate_status"], "passed")
            self.assertTrue((output / "best.py").is_file())
            self.assertTrue((output / "best.step").is_file())
            self.assertTrue((output / "best.stl").is_file())
            self.assertTrue((output / "validation_initial.json").is_file())
            self.assertTrue((output / "validation_final.json").is_file())
            self.assertTrue((output / "validation_history.jsonl").is_file())
            final_report = json.loads((output / "validation_final.json").read_text(encoding="utf-8"))
            self.assertEqual(final_report["candidate_status"], "passed")

    def test_nextgen_rejects_required_incomplete_clearance_coverage(self):
        from cadio.nextgen.cadquery_evaluator import CadQuerySectionEvaluator
        from cadio.nextgen.task_spec import ConstraintSpec, ObjectiveSpec, TaskSpec

        source = """import cadquery as cq
base = cq.Workplane("XY").box(50, 40, 10)
partial_tool = cq.Workplane("XY").circle(3).extrude(2)
result = base.cut(partial_tool)
"""

        class IdentityAdapter:
            def apply_all(self, source_text, features, design):
                return source_text

        task = TaskSpec(
            objective=ObjectiveSpec(metric="area_moment_of_inertia", axis="X", section_axis="Z"),
            constraints=(ConstraintSpec("minimum_clearance", "clearance_mm", ">=", 1.5),),
        )
        with self.assertRaisesRegex(ValueError, "clearance coverage is incomplete"):
            CadQuerySectionEvaluator(
                source, [{"plane": "XY", "validation": {}}], IdentityAdapter(), task,
                objective_stations=5, clearance_stations=9,
            )

    def test_nextgen_does_not_claim_shared_pipeline_ran_without_bridge(self):
        from cadio.nextgen.cadquery_evaluator import CadQuerySectionEvaluator
        from cadio.nextgen.task_spec import ObjectiveSpec, TaskSpec

        source = """import cadquery as cq
base = cq.Workplane("XY").box(50, 40, 10)
tool = cq.Workplane("XY").circle(3).extrude(11, both=True)
result = base.cut(tool)
"""

        class IdentityAdapter:
            def apply_all(self, source_text, features, design):
                return source_text

        evaluator = CadQuerySectionEvaluator(
            source,
            [{"plane": "XY", "validation": {}}],
            IdentityAdapter(),
            TaskSpec(objective=ObjectiveSpec(metric="area_moment_of_inertia", axis="X", section_axis="Z")),
            objective_stations=5,
            clearance_stations=5,
        )
        result = evaluator({})
        self.assertEqual(result.diagnostics["geometry_validation"], "not_run")
        self.assertEqual(result.diagnostics["legacy_geometry_constraints"], "passed")

    def test_saved_best_rebuild_mismatch_is_a_required_failure(self):
        records = tuple({"station_fraction": x, "inertia_mm4": 100.0, "area_mm2": 10.0} for x in (0.12, 0.31, 0.5, 0.69, 0.88))
        measurement = SectionMeasurement(
            inertia_mm4=100.0, objective_records=records,
            clearance_samples_mm=(2.0, 2.0, 2.0), station_records=(),
            objective_coverage={"requested": 5, "evaluated": 5, "missing": 0, "failed": 0, "coverage_ratio": 1.0},
            clearance_coverage={"requested": 3, "evaluated": 3, "missing": 0, "failed": 0, "coverage_ratio": 1.0},
            minimum_clearance_mm=2.0,
        )
        result = saved_best_rebuild_check(
            measurement, measurement,
            reference_volume_mm3=100.0, rebuilt_volume_mm3=101.0,
            reference_bbox_mm=(0, 10, 0, 10, 0, 10),
            rebuilt_bbox_mm=(0, 10, 0, 10, 0, 10),
        )
        self.assertEqual(result.status, ValidationStatus.FAILED)
        base = GeometryValidationPipeline([
            ValidationCheck("brep", lambda _: ValidationCheckResult("brep", ValidationStatus.PASSED, "valid")),
        ]).run({})
        report = append_validation_check(base, result)
        self.assertEqual(report.candidate_status, ValidationStatus.FAILED)

    def test_incomplete_objective_coverage_is_not_admissible(self):
        shape = self.cq.Workplane("XY").box(20, 10, 5)
        measurement = SectionMeasurement(
            inertia_mm4=None, objective_records=(), clearance_samples_mm=(2.0, None, 2.0),
            station_records=(),
            objective_coverage={"requested": 5, "evaluated": 4, "missing": 1, "failed": 0, "coverage_ratio": 0.8},
            clearance_coverage={"requested": 3, "evaluated": 2, "missing": 1, "failed": 0, "coverage_ratio": 2/3},
            minimum_clearance_mm=2.0,
        )
        report = build_candidate_validation_report(
            shape, shape, measurement, expected_solids=1,
            max_relative_volume_change=5e-4, max_bbox_delta_mm=0.05,
            minimum_clearance_mm=1.5,
        )
        self.assertEqual(report.candidate_status, ValidationStatus.INCONCLUSIVE)


class WebValidationContractTests(unittest.TestCase):
    def test_optimize_request_accepts_explicit_3d_diagnostic_controls(self):
        try:
            from webapp.server import UniversalOptimizeRequest
        except ImportError as exc:
            self.skipTest(f"Web dependencies unavailable: {exc}")
        body = UniversalOptimizeRequest.model_validate({
            "code": "import cadquery as cq\nresult = cq.Workplane('XY').box(10,10,10)",
            "diagnose_3d_thickness": True,
            "thickness_max_samples": 512,
        })
        self.assertTrue(body.diagnose_3d_thickness)
        self.assertEqual(body.thickness_max_samples, 512)

    def test_job_polling_preserves_validation_payload(self):
        try:
            from webapp import server
        except ImportError as exc:
            self.skipTest(f"Web dependencies unavailable: {exc}")
        job_id = "validation-contract-test"
        payload = {"status": "inconclusive", "candidate_status": "failed", "final": {"checks": []}}
        server.JOBS[job_id] = {"job_id": job_id, "status": "failed", "validation": payload}
        try:
            self.assertEqual(server.get_job(job_id)["validation"], payload)
        finally:
            server.JOBS.pop(job_id, None)

    def test_frontend_contains_explicit_three_state_validation_labels(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        html = (root / "webapp/static/universal.html").read_text(encoding="utf-8")
        script = (root / "webapp/static/universal.js").read_text(encoding="utf-8")
        self.assertIn('id="validationPanel"', html)
        self.assertIn("НЕ ДОКАЗАНО / НЕДОСТАТОЧНО ДАННЫХ", script)
        self.assertIn("НАРУШЕНИЕ", script)
        self.assertIn("renderValidation", script)


if __name__ == "__main__":
    unittest.main()
