import unittest

from cadio.nextgen.task_spec import (
    ConstraintSpec, DesignVariableSpec, ObjectiveSpec, TaskSpec,
)
from cadio.objectives.section_inertia import (
    loops_section_properties, polygon_section_properties,
)


class SectionInertiaTests(unittest.TestCase):
    def test_rectangle_exact_properties(self):
        # Rectangle: width 20 (X), height 10 (Y).
        p = polygon_section_properties([(0, 0), (20, 0), (20, 10), (0, 10)])
        self.assertAlmostEqual(p["area"], 200.0)
        self.assertAlmostEqual(p["centroid_x"], 10.0)
        self.assertAlmostEqual(p["centroid_y"], 5.0)
        self.assertAlmostEqual(p["Ix"], 20 * 10**3 / 12)
        self.assertAlmostEqual(p["Iy"], 10 * 20**3 / 12)
        self.assertAlmostEqual(p["Ixy"], 0.0)
        self.assertGreater(p["I1"], p["I2"])

    def test_hole_subtracted_by_clockwise_loop(self):
        outer = [(0, 0), (20, 0), (20, 20), (0, 20)]
        hole = [(5, 5), (5, 15), (15, 15), (15, 5)]
        p = loops_section_properties([outer, hole])
        self.assertAlmostEqual(p["area"], 300.0)
        self.assertAlmostEqual(p["centroid_x"], 10.0)
        self.assertAlmostEqual(p["centroid_y"], 10.0)
        self.assertAlmostEqual(p["Ix"], (20*20**3 - 10*10**3) / 12)

    def test_bad_orientation_is_rejected(self):
        with self.assertRaises(ValueError):
            loops_section_properties([[(0, 0), (0, 10), (10, 10), (10, 0)]])


class TaskSpecTests(unittest.TestCase):
    def test_round_trip_json(self):
        task = TaskSpec(
            objective=ObjectiveSpec(metric="Iy", axis="Y"),
            variables=(DesignVariableSpec("hole1_d", "hole_1", "diameter", 4, 20, 10),),
            constraints=(ConstraintSpec("wall", "min_wall", ">=", 2.5),),
            permitted_operations=("modify_existing", "add_elements"),
        )
        restored = TaskSpec.from_json(task.to_json())
        self.assertEqual(restored, task)

    def test_invalid_bounds_rejected(self):
        with self.assertRaises(ValueError):
            DesignVariableSpec("x", "feature", "radius", 10, 2, 5)

    def test_duplicate_variables_rejected(self):
        v = DesignVariableSpec("x", "feature", "radius", 1, 10, 2)
        with self.assertRaises(ValueError):
            TaskSpec(variables=(v, v))


    def test_generic_optimizer_obeys_hard_constraint(self):
        from cadio.nextgen.problem import Evaluation, OptimizationProblem
        task = TaskSpec(
            objective=ObjectiveSpec(metric="score", direction="maximize"),
            variables=(DesignVariableSpec("x", "demo", "x", 0, 10, 1),),
            constraints=(ConstraintSpec("x_limit", "x", "<=", 6),),
        )
        problem = OptimizationProblem(
            task,
            lambda design: Evaluation(
                metrics={"score": -(design["x"] - 8.0) ** 2},
                constraints={"x": design["x"]},
            ),
        )
        result = problem.solve(method="SLSQP", max_iterations=80)
        self.assertTrue(result.feasible)
        self.assertAlmostEqual(result.design["x"], 6.0, places=4)

    def test_evaluator_exception_rejects_candidate(self):
        from cadio.nextgen.problem import OptimizationProblem
        task = TaskSpec(
            objective=ObjectiveSpec(metric="score"),
            variables=(DesignVariableSpec("x", "demo", "x", 0, 1, 0.5),),
        )
        problem = OptimizationProblem(task, lambda design: (_ for _ in ()).throw(RuntimeError("bad B-Rep")))
        evaluation = problem._evaluate([0.5])
        self.assertFalse(evaluation.valid)
        self.assertIn("bad B-Rep", evaluation.diagnostics["evaluation_error"])


if __name__ == "__main__":
    unittest.main()


class SectionGeometryValidationTests(unittest.TestCase):
    def test_self_intersecting_ring_is_rejected(self):
        bow_tie = [(0, 0), (10, 10), (0, 10), (10, 0)]
        with self.assertRaisesRegex(ValueError, "self-intersects"):
            polygon_section_properties(bow_tie)

    def test_hole_must_be_strictly_inside_and_clockwise(self):
        outer = [(0, 0), (20, 0), (20, 20), (0, 20)]
        outside_hole = [(25, 5), (25, 15), (30, 15), (30, 5)]
        with self.assertRaisesRegex(ValueError, "orientation"):
            loops_section_properties([outer, outside_hole])

    def test_crossing_or_touching_loops_are_rejected(self):
        outer = [(0, 0), (10, 0), (10, 10), (0, 10)]
        touching = [(10, 2), (10, 8), (14, 8), (14, 2)]
        with self.assertRaisesRegex(ValueError, "intersect or touch"):
            loops_section_properties([outer, touching])

    def test_nested_island_uses_alternating_orientation(self):
        outer = [(0, 0), (20, 0), (20, 20), (0, 20)]
        hole = [(5, 5), (5, 15), (15, 15), (15, 5)]
        island = [(8, 8), (12, 8), (12, 12), (8, 12)]
        props = loops_section_properties([outer, hole, island])
        self.assertAlmostEqual(props["area"], 316.0)
        self.assertAlmostEqual(props["centroid_x"], 10.0)
        self.assertAlmostEqual(props["centroid_y"], 10.0)

    def test_large_translation_does_not_change_centroidal_inertia(self):
        base = polygon_section_properties([(0, 0), (20, 0), (20, 10), (0, 10)])
        moved = polygon_section_properties([
            (1e9, -1e9), (1e9 + 20, -1e9),
            (1e9 + 20, -1e9 + 10), (1e9, -1e9 + 10),
        ])
        self.assertAlmostEqual(base["Ix"], moved["Ix"], places=7)
        self.assertAlmostEqual(base["Iy"], moved["Iy"], places=7)
        self.assertAlmostEqual(moved["centroid_x"], 1e9 + 10.0, places=6)

    def test_small_scale_geometry_is_supported(self):
        props = polygon_section_properties([
            (0.0, 0.0), (1e-6, 0.0), (1e-6, 1e-6), (0.0, 1e-6),
        ])
        self.assertAlmostEqual(props["area"], 1e-12, delta=1e-24)
        self.assertGreater(props["Ix"], 0.0)

    def test_non_finite_coordinates_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "non-finite"):
            polygon_section_properties([(0, 0), (1, 0), (1, float("nan")), (0, 1)])


class TaskSpecHardeningTests(unittest.TestCase):
    def test_axis_names_are_normalized(self):
        spec = ObjectiveSpec(metric="Ix", axis="x", section_axis="y")
        self.assertEqual(spec.axis, "X")
        self.assertEqual(spec.section_axis, "Y")

    def test_bending_and_section_axes_must_differ(self):
        with self.assertRaisesRegex(ValueError, "must be different"):
            ObjectiveSpec(axis="x", section_axis="X")

    def test_integer_variable_rejects_fractional_bounds(self):
        with self.assertRaisesRegex(ValueError, "must be integral"):
            DesignVariableSpec("count", "holes", "count", 0.5, 5, 2, kind="integer")

    def test_binary_variable_requires_integral_initial(self):
        with self.assertRaisesRegex(ValueError, "must be integral"):
            DesignVariableSpec("enabled", "hole", "enabled", 0, 1, 0.5, kind="binary")

    def test_weighted_mean_requires_positive_weights(self):
        task = TaskSpec(
            objective=ObjectiveSpec(metric="combined", aggregation="weighted_mean", weights={"Ix": 0, "Iy": 0}),
            variables=(DesignVariableSpec("x", "feature", "x", 0, 1, 0.5),),
        )
        self.assertTrue(any("positive total weight" in item for item in task.validate_for_execution()))


class OptimizationHardeningTests(unittest.TestCase):
    def test_returns_best_feasible_candidate_seen_not_last_vector(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from cadio.nextgen.problem import Evaluation, OptimizationProblem

        task = TaskSpec(
            objective=ObjectiveSpec(metric="score", direction="maximize"),
            variables=(DesignVariableSpec("x", "demo", "x", 0, 1, 0.1),),
            constraints=(ConstraintSpec("upper", "x", "<=", 1.0),),
        )
        problem = OptimizationProblem(
            task,
            lambda design: Evaluation(metrics={"score": design["x"]}, constraints={"x": design["x"]}),
        )

        def fake_minimize(fun, x0, **kwargs):
            fun([0.75])  # feasible intermediate candidate, better than baseline
            return SimpleNamespace(x=[0.1], success=True, message="simulated terminal point", nit=1)

        with patch("scipy.optimize.minimize", side_effect=fake_minimize):
            result = problem.solve(method="SLSQP", max_iterations=5)

        self.assertTrue(result.feasible)
        self.assertAlmostEqual(result.design["x"], 0.75)
        self.assertAlmostEqual(result.objective_value, 0.75)
        self.assertEqual(result.selected_from, "search")
        self.assertAlmostEqual(result.improvement_percent, 650.0)

    def test_preserves_baseline_when_search_candidate_is_worse(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from cadio.nextgen.problem import Evaluation, OptimizationProblem

        task = TaskSpec(
            objective=ObjectiveSpec(metric="score", direction="maximize"),
            variables=(DesignVariableSpec("x", "demo", "x", 0, 1, 0.8),),
        )
        problem = OptimizationProblem(task, lambda design: Evaluation(metrics={"score": design["x"]}))

        def fake_minimize(fun, x0, **kwargs):
            fun([0.2])
            return SimpleNamespace(x=[0.1], success=True, message="simulated regression", nit=1)

        with patch("scipy.optimize.minimize", side_effect=fake_minimize):
            result = problem.solve(method="SLSQP", max_iterations=5)

        self.assertTrue(result.feasible)
        self.assertEqual(result.selected_from, "baseline")
        self.assertAlmostEqual(result.design["x"], 0.8)
        self.assertAlmostEqual(result.improvement_percent, 0.0)

    def test_discrete_cache_uses_decoded_design(self):
        from cadio.nextgen.problem import Evaluation, OptimizationProblem
        calls = []
        task = TaskSpec(
            objective=ObjectiveSpec(metric="score"),
            variables=(DesignVariableSpec("count", "demo", "count", 1, 5, 2, kind="integer"),),
        )
        problem = OptimizationProblem(task, lambda design: (calls.append(design["count"]) or Evaluation(metrics={"score": design["count"]})))
        first = problem._evaluate([2.1])
        second = problem._evaluate([2.4])
        self.assertEqual(first.metrics, second.metrics)
        self.assertEqual(calls, [2.0])

    def test_missing_constraint_measurement_rejects_candidate_without_exception(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from cadio.nextgen.problem import Evaluation, OptimizationProblem

        task = TaskSpec(
            objective=ObjectiveSpec(metric="score"),
            variables=(DesignVariableSpec("x", "demo", "x", 0, 1, 0.2),),
            constraints=(ConstraintSpec("wall", "clearance", ">=", 2.0),),
        )

        def evaluator(design):
            if design["x"] > 0.4:
                return Evaluation(metrics={"score": design["x"]}, constraints={})
            return Evaluation(metrics={"score": design["x"]}, constraints={"clearance": 2.0})

        problem = OptimizationProblem(task, evaluator)

        def fake_minimize(fun, x0, **kwargs):
            residual = kwargs["constraints"][0]["fun"]([0.8])
            self.assertLess(residual, -1e10)
            return SimpleNamespace(x=[0.8], success=False, message="candidate rejected", nit=1)

        with patch("scipy.optimize.minimize", side_effect=fake_minimize):
            result = problem.solve(method="SLSQP", max_iterations=5)
        self.assertTrue(result.feasible)  # original baseline remains available
        self.assertAlmostEqual(result.design["x"], 0.2)

    def test_weighted_mean_objective_is_applied(self):
        from cadio.nextgen.problem import Evaluation, OptimizationProblem
        task = TaskSpec(
            objective=ObjectiveSpec(
                metric="combined", direction="maximize", aggregation="weighted_mean",
                weights={"Ix": 1.0, "Iy": 3.0},
            ),
            variables=(DesignVariableSpec("x", "demo", "x", 0, 1, 0.4),),
        )
        problem = OptimizationProblem(
            task,
            lambda design: Evaluation(metrics={"Ix": design["x"], "Iy": 2 * design["x"]}),
        )
        result = problem.solve(method="SLSQP", max_iterations=30)
        self.assertTrue(result.feasible)
        self.assertAlmostEqual(result.objective_value, 1.75, places=4)


class FeatureAdapterRegistryTests(unittest.TestCase):
    def test_discovery_and_contract_validation(self):
        from cadio.features.registry import FeatureAdapter, FeatureRegistry

        class DemoAdapter(FeatureAdapter):
            feature_type = "demo"

            def discover(self, source, geometry_context=None):
                return [{"feature_id": "demo:0", "recognition_confidence": 0.95, "line": 1}]

            def design_variables(self, feature):
                return [{"name": "demo_x", "target": feature["feature_id"], "parameter": "x", "lower": 0, "upper": 5, "initial": 1}]

            def apply(self, source, feature, values):
                return source + f"\n# applied={values['demo_x']}"

            def validate(self, before, after, feature):
                return [] if after == "valid" else ["invalid result"]

        registry = FeatureRegistry()
        registry.register(DemoAdapter())
        found = registry.discover_all("model source")
        self.assertEqual(found[0]["feature_id"], "demo:0")
        self.assertEqual(found[0]["geometry_verified"], False)
        variable = registry.design_variables(found[0])[0]
        self.assertEqual(variable["name"], "demo_x")
        changed = registry.apply("model", found[0], {"demo_x": 2.5})
        self.assertIn("applied=2.5", changed)
        self.assertEqual(registry.validate(found[0], "before", "valid"), [])

    def test_invalid_confidence_and_duplicate_feature_ids_are_rejected(self):
        from cadio.features.registry import FeatureAdapter, FeatureRegistry

        class BadAdapter(FeatureAdapter):
            feature_type = "bad"

            def discover(self, source, geometry_context=None):
                return [
                    {"feature_id": "same", "recognition_confidence": 1.2},
                    {"feature_id": "same", "recognition_confidence": 0.9},
                ]

            def design_variables(self, feature): return []
            def apply(self, source, feature, values): return source
            def validate(self, before, after, feature): return []

        registry = FeatureRegistry()
        registry.register(BadAdapter())
        with self.assertRaisesRegex(ValueError, r"\[0, 1\]"):
            registry.discover("bad", "source")

        class DuplicateAdapter(BadAdapter):
            feature_type = "duplicate"

            def discover(self, source, geometry_context=None):
                return [
                    {"feature_id": "same", "recognition_confidence": 1.0},
                    {"feature_id": "same", "recognition_confidence": 0.9},
                ]

        registry = FeatureRegistry()
        registry.register(DuplicateAdapter())
        with self.assertRaisesRegex(ValueError, "duplicate feature IDs"):
            registry.discover("duplicate", "source")


class UniversalCutAdapterTests(unittest.TestCase):
    @staticmethod
    def _fake_universal_module():
        import types

        class FakeCut:
            def __init__(self, index, line, profile_id):
                self.index = index
                self.operation = "cut"
                self.plane = "XY"
                self.section_axis = "Z"
                self.profile_types = ["circle"]
                self.line = line
                self.column = 0
                self.variable_chain = [f"tool_{index}"]
                self.parameter_kind = "tool"
                self.profile_ids = {1000 + index: profile_id}

            def public(self):
                return {
                    "index": self.index,
                    "operation": self.operation,
                    "plane": self.plane,
                    "section_axis": self.section_axis,
                    "profile_types": self.profile_types,
                    "line": self.line,
                    "column": self.column,
                    "variable_chain": self.variable_chain,
                    "parameter_kind": self.parameter_kind,
                    "boolean_composition": False,
                    "profiles": [{"profile_id": next(iter(self.profile_ids.values())),
                                  "type": "circle", "line": self.line, "column": 5}],
                }

        fake_features = [FakeCut(0, 2, 0), FakeCut(1, 3, 1)]
        module = types.ModuleType("cadio.universal")
        module.extract_cut_features = lambda source: fake_features

        def parameterize(source, features, *, optimize_positions=False, optimize_sizes=False):
            lines = [source, ""]
            for item in features:
                for profile_id in item.profile_ids.values():
                    lines.append(f"aspect_{profile_id} = cadio_aspect_{profile_id}")
                    if optimize_sizes:
                        lines.append(f"size_{profile_id} = cadio_size_{profile_id}")
                if optimize_positions:
                    lines.extend([
                        f"u_{item.index} = cadio_shift_u_{item.index}",
                        f"v_{item.index} = cadio_shift_v_{item.index}",
                    ])
            return "\n".join(lines) + "\n"

        module._parameterize = parameterize
        return module

    def test_discovers_ast_cut_features_and_generates_variables(self):
        from unittest.mock import patch
        from cadio.features.universal_cut import UniversalCutFeatureAdapter

        source = "import cadquery as cq\nmodel = cq.Workplane('XY')\n"
        adapter = UniversalCutFeatureAdapter()
        with patch.dict("sys.modules", {"cadio.universal": self._fake_universal_module()}):
            found = adapter.discover(source)
            self.assertEqual(len(found), 2)
            self.assertTrue(all(item["recognition_mode"] == "static_python_ast" for item in found))
            self.assertTrue(all(item["geometry_verified"] is False for item in found))
            variables = adapter.design_variables(found[0])
            self.assertEqual(variables[0]["name"], "cut_profile_0_aspect_log")

    def test_apply_all_changes_multiple_features_in_one_source_revision(self):
        from unittest.mock import patch
        from cadio.features.universal_cut import UniversalCutFeatureAdapter

        source = "import cadquery as cq\nmodel = cq.Workplane('XY')\n"
        adapter = UniversalCutFeatureAdapter()
        with patch.dict("sys.modules", {"cadio.universal": self._fake_universal_module()}):
            found = adapter.discover(source, {"allow_size_change": True})
            result = adapter.apply_all(source, found, {
                "cut_profile_0_aspect_log": 0.1,
                "cut_profile_1_aspect_log": -0.2,
                "cut_profile_0_size_log": 0.05,
            })
        self.assertIn("aspect_0 = 0.1", result)
        self.assertIn("aspect_1 = -0.2", result)
        self.assertIn("size_0 = 0.05", result)
        self.assertIn("size_1 = 0.0", result)
        self.assertNotIn("cadio_aspect_", result)
        compile(result, "<adapter-test>", "exec")

    def test_stale_feature_record_is_rejected(self):
        from unittest.mock import patch
        from cadio.features.universal_cut import UniversalCutFeatureAdapter

        source = "import cadquery as cq\nmodel = cq.Workplane('XY')\n"
        adapter = UniversalCutFeatureAdapter()
        with patch.dict("sys.modules", {"cadio.universal": self._fake_universal_module()}):
            found = adapter.discover(source)
            with self.assertRaisesRegex(ValueError, "different source revision"):
                adapter.apply(source + "# changed\n", found[0], {})

    def test_registry_rejects_out_of_bounds_variable_before_adapter_apply(self):
        from unittest.mock import patch
        from cadio.features.registry import FeatureRegistry
        from cadio.features.universal_cut import UniversalCutFeatureAdapter

        source = "import cadquery as cq\nmodel = cq.Workplane('XY')\n"
        registry = FeatureRegistry()
        registry.register(UniversalCutFeatureAdapter())
        with patch.dict("sys.modules", {"cadio.universal": self._fake_universal_module()}):
            feature = registry.discover("cut_profile", source)[0]
            with self.assertRaisesRegex(ValueError, "outside its bounds"):
                registry.apply(source, feature, {"cut_profile_0_aspect_log": 100.0})


class ObjectiveAggregationTests(unittest.TestCase):
    def _evaluate_objective(self, aggregation):
        from cadio.nextgen.problem import Evaluation, OptimizationProblem

        task = TaskSpec(
            objective=ObjectiveSpec(
                metric="worst_station_Ix", metrics=("station_1_Ix", "station_2_Ix", "station_3_Ix"),
                direction="maximize", aggregation=aggregation,
            ),
            variables=(DesignVariableSpec("x", "demo", "x", 0, 1, 0.5),),
        )
        problem = OptimizationProblem(
            task,
            lambda design: Evaluation(metrics={
                "station_1_Ix": 10.0, "station_2_Ix": 20.0, "station_3_Ix": 40.0,
            }),
        )
        result = problem.solve(method="SLSQP", max_iterations=2)
        return result.objective_value

    def test_minimum_aggregation_uses_worst_section(self):
        self.assertAlmostEqual(self._evaluate_objective("minimum"), 10.0)

    def test_mean_aggregation_uses_all_sections(self):
        self.assertAlmostEqual(self._evaluate_objective("mean"), 70.0 / 3.0)

    def test_maximum_aggregation_uses_best_section(self):
        self.assertAlmostEqual(self._evaluate_objective("maximum"), 40.0)

    def test_single_aggregation_rejects_multiple_metrics(self):
        with self.assertRaisesRegex(ValueError, "exactly one"):
            ObjectiveSpec(metric="Ix", metrics=("Ix", "Iy"), aggregation="single")

    def test_metrics_round_trip_through_task_json(self):
        task = TaskSpec(
            objective=ObjectiveSpec(metric="Ix_min", metrics=("Ix_a", "Ix_b"), aggregation="minimum"),
            variables=(DesignVariableSpec("x", "feature", "x", 0, 1, 0.5),),
        )
        restored = TaskSpec.from_json(task.to_json())
        self.assertEqual(restored.objective.metric_names, ("Ix_a", "Ix_b"))


class CadQuerySectionEvaluatorTests(unittest.TestCase):
    @staticmethod
    def _mock_modules():
        import re
        import types

        universal = UniversalCutAdapterTests._fake_universal_module()

        class FakeShape:
            def __init__(self, source):
                values = re.findall(r"aspect_\d+\s*=\s*(-?\d+(?:\.\d+)?)", source)
                self.aspect_values = [float(value) for value in values]
                self.volume = 100.0
                self.bbox = (0.0, 100.0, 0.0, 40.0, 0.0, 20.0)
                self.inertia = 100.0 + sum(abs(value) for value in self.aspect_values) * 10.0
                self.clearance = 3.0
                self.solid_count = 1

        universal._execute = lambda source: FakeShape(source)
        universal._bbox_tuple = lambda shape: shape.bbox

        def section_measure(shape, section_axis, bending_axis, *, stations=5, clearance_stations=21):
            records = [
                {"station_fraction": 0.2, "inertia_mm4": shape.inertia},
                {"station_fraction": 0.8, "inertia_mm4": shape.inertia * 1.1},
            ]
            return sum(item["inertia_mm4"] for item in records) / 2.0, records, shape.clearance

        universal._section_measure = section_measure

        # Detailed measurement contract used by CadQuerySectionEvaluator.
        from cadio.validation.legacy_integration import SectionMeasurement

        def section_measure_detailed(
            shape, section_axis, bending_axis, *, stations=5,
            clearance_stations=21,
        ):
            records = tuple(
                {
                    "station_fraction": (index + 1) / (stations + 1),
                    "inertia_mm4": shape.inertia * (1.0 + 0.1 * index),
                }
                for index in range(stations)
            )
            clearance_count = (
                stations if clearance_stations is None else clearance_stations
            )
            clearance_samples = tuple(
                float(shape.clearance) for _ in range(clearance_count)
            )

            return SectionMeasurement(
                inertia_mm4=sum(
                    item["inertia_mm4"] for item in records
                ) / len(records),
                objective_records=records,
                clearance_samples_mm=clearance_samples,
                station_records=records,
                objective_coverage={
                    "requested": stations,
                    "evaluated": len(records),
                },
                clearance_coverage={
                    "requested": clearance_count,
                    "evaluated": len(clearance_samples),
                },
                minimum_clearance_mm=(
                    min(clearance_samples) if clearance_samples else None
                ),
            )

        universal._section_measure_detailed = section_measure_detailed

        math_core = types.ModuleType("cadio.math_core")
        math_core.__path__ = []
        snapshot_module = types.ModuleType("cadio.math_core.geometry_snapshot")

        class FakeSnapshot:
            def __init__(self, shape):
                self.bbox = shape.bbox
                self.volume_mm3 = shape.volume
                self.solid_count = shape.solid_count
                self.is_valid = True

            @classmethod
            def capture(cls, shape):
                return cls(shape)

            def volume_relative_delta(self, other):
                return abs(other.volume_mm3 - self.volume_mm3) / self.volume_mm3

            def max_bbox_delta(self, other):
                return max(abs(a - b) for a, b in zip(self.bbox, other.bbox))

            def diagnostics(self):
                return {"bbox": list(self.bbox), "volume_mm3": self.volume_mm3,
                        "solid_count": self.solid_count, "is_valid": self.is_valid}

        snapshot_module.GeometrySnapshot = FakeSnapshot
        return {
            "cadio.universal": universal,
            "cadio.math_core": math_core,
            "cadio.math_core.geometry_snapshot": snapshot_module,
        }

    def test_evaluator_reports_real_geometry_contract_metrics(self):
        from unittest.mock import patch
        from cadio.features.universal_cut import UniversalCutFeatureAdapter
        from cadio.nextgen.cadquery_evaluator import CadQuerySectionEvaluator, design_variables_for_features

        source = "import cadquery as cq\nmodel = cq.Workplane('XY')\n"
        adapter = UniversalCutFeatureAdapter()
        modules = self._mock_modules()
        with patch.dict("sys.modules", modules):
            features = adapter.discover(source)
            variable_specs = design_variables_for_features(adapter, features)
            task = TaskSpec(
                objective=ObjectiveSpec(
                    metric="min_section_inertia_mm4", axis="Y", section_axis="Z",
                    aggregation="minimum",
                ),
                variables=variable_specs,
                constraints=(ConstraintSpec(
                    "minimum_wall", "min_sampled_clearance_mm", ">=", 2.0,
                ),),
            )
            evaluator = CadQuerySectionEvaluator(source, features, adapter, task)
            baseline = evaluator.baseline_evaluation()
            self.assertTrue(baseline.valid)
            candidate = evaluator({"cut_profile_0_aspect_log": 0.1})

        self.assertTrue(candidate.valid, candidate.diagnostics)
        self.assertGreater(candidate.metrics["min_section_inertia_mm4"], baseline.metrics["min_section_inertia_mm4"])
        self.assertEqual(candidate.constraints["min_sampled_clearance_mm"], 3.0)
        self.assertEqual(candidate.diagnostics["analysis_type"], "sampled_geometric_section_inertia_not_FEA")

    def test_evaluator_rejects_volume_contract_violation(self):
        from unittest.mock import patch
        from cadio.features.universal_cut import UniversalCutFeatureAdapter
        from cadio.nextgen.cadquery_evaluator import CadQuerySectionEvaluator

        source = "import cadquery as cq\nmodel = cq.Workplane('XY')\n"
        adapter = UniversalCutFeatureAdapter()
        modules = self._mock_modules()
        universal = modules["cadio.universal"]
        original_execute = universal._execute

        def execute(source_text):
            shape = original_execute(source_text)
            if "size_0 = 0.1" in source_text:
                shape.volume = 110.0
            return shape

        universal._execute = execute
        with patch.dict("sys.modules", modules):
            features = adapter.discover(source, {"allow_size_change": True})
            from cadio.nextgen.cadquery_evaluator import design_variables_for_features
            variables = design_variables_for_features(adapter, features)
            task = TaskSpec(
                objective=ObjectiveSpec(metric="area_moment_of_inertia", axis="Y", section_axis="Z"),
                variables=variables,
            )
            evaluator = CadQuerySectionEvaluator(source, features, adapter, task, preserve_volume=True)
            with self.assertRaisesRegex(ValueError, "volume changed"):
                evaluator({"cut_profile_0_size_log": 0.1})


class AdapterContextSafetyTests(unittest.TestCase):
    def test_string_boolean_is_not_accepted_as_position_flag(self):
        from cadio.features.universal_cut import UniversalCutFeatureAdapter
        with self.assertRaisesRegex(ValueError, "allow_position_change must be a boolean"):
            UniversalCutFeatureAdapter._context({"allow_position_change": "false"})

    def test_boolean_bbox_dimension_is_rejected(self):
        from cadio.features.universal_cut import UniversalCutFeatureAdapter
        with self.assertRaisesRegex(ValueError, "bbox_size_mm"):
            UniversalCutFeatureAdapter._context({
                "allow_position_change": True,
                "bbox_size_mm": [100, True, 20],
            })


class CadQueryEvaluatorContextTests(unittest.TestCase):
    def test_volume_change_is_allowed_only_when_feature_context_disables_preservation(self):
        from unittest.mock import patch
        from cadio.features.universal_cut import UniversalCutFeatureAdapter
        from cadio.nextgen.cadquery_evaluator import CadQuerySectionEvaluator, design_variables_for_features

        source = "import cadquery as cq\nmodel = cq.Workplane('XY')\n"
        adapter = UniversalCutFeatureAdapter()
        modules = CadQuerySectionEvaluatorTests._mock_modules()
        universal = modules["cadio.universal"]
        original_execute = universal._execute

        def execute(source_text):
            shape = original_execute(source_text)
            if "size_0 = 0.1" in source_text:
                shape.volume = 110.0
            return shape

        universal._execute = execute
        with patch.dict("sys.modules", modules):
            features = adapter.discover(source, {
                "allow_size_change": True,
                "preserve_volume": False,
            })
            variables = design_variables_for_features(adapter, features)
            task = TaskSpec(
                objective=ObjectiveSpec(metric="area_moment_of_inertia", axis="Y", section_axis="Z"),
                variables=variables,
            )
            evaluator = CadQuerySectionEvaluator(source, features, adapter, task)
            candidate = evaluator({"cut_profile_0_size_log": 0.1})
        self.assertTrue(candidate.valid, candidate.diagnostics)
        self.assertAlmostEqual(candidate.constraints["volume_change_percent"], 10.0)

    def test_position_bbox_context_must_match_real_baseline_dimensions(self):
        from unittest.mock import patch
        from cadio.features.universal_cut import UniversalCutFeatureAdapter
        from cadio.nextgen.cadquery_evaluator import CadQuerySectionEvaluator, design_variables_for_features

        source = "import cadquery as cq\nmodel = cq.Workplane('XY')\n"
        adapter = UniversalCutFeatureAdapter()
        modules = CadQuerySectionEvaluatorTests._mock_modules()
        with patch.dict("sys.modules", modules):
            features = adapter.discover(source, {
                "allow_position_change": True,
                "bbox_size_mm": [99, 40, 20],
            })
            variables = design_variables_for_features(adapter, features)
            task = TaskSpec(
                objective=ObjectiveSpec(metric="area_moment_of_inertia", axis="Y", section_axis="Z"),
                variables=variables,
            )
            with self.assertRaisesRegex(ValueError, "does not match"):
                CadQuerySectionEvaluator(source, features, adapter, task)


class DifferentialEvolutionConstraintTests(unittest.TestCase):
    def test_hard_constraints_are_enforced_independently_of_objective_scale(self):
        from cadio.nextgen.problem import Evaluation, OptimizationProblem

        task = TaskSpec(
            objective=ObjectiveSpec(metric="score", direction="maximize"),
            variables=(DesignVariableSpec("x", "demo", "x", 0, 1, 0.1),),
            constraints=(ConstraintSpec("upper_bound", "x_metric", "<=", 0.2),),
        )
        problem = OptimizationProblem(
            task,
            lambda design: Evaluation(metrics={"score": 1e15 * design["x"]},
                                      constraints={"x_metric": design["x"]}),
        )
        result = problem.solve(method="differential_evolution", max_iterations=25,
                               population_size=8, seed=17)
        self.assertTrue(result.feasible, result.message)
        self.assertLessEqual(result.design["x"], 0.2 + 1e-6)
        self.assertGreaterEqual(result.design["x"], 0.0)


class AdjacentEdgeOverlapTests(unittest.TestCase):
    def test_adjacent_collinear_edges_that_backtrack_are_rejected(self):
        points = [(0, 0), (3, 0), (1, 0), (1, 2), (0, 2)]
        with self.assertRaisesRegex(ValueError, "overlapping adjacent edges"):
            polygon_section_properties(points)


class RealCadQueryIntegrationTests(unittest.TestCase):
    def test_nextgen_optimizer_rebuilds_real_brep_and_improves_section_inertia(self):
        try:
            import cadquery as cq
            from OCP.BRepExtrema import BRepExtrema_DistShapeShape
            from OCP.BRepGProp import BRepGProp
            from OCP.GProp import GProp_GProps
        except Exception as exc:
            self.skipTest(f"CadQuery/OpenCascade integration dependencies unavailable: {exc}")

        import math
        import types
        from unittest.mock import patch

        class FakeCut:
            index = 0
            operation = "cut"
            plane = "XY"
            section_axis = "Z"
            profile_types = ["ellipse"]
            line = 4
            column = 0
            variable_chain = ["tool"]
            parameter_kind = "tool"
            profile_ids = {101: 0}

            def public(self):
                return {
                    "index": self.index, "operation": self.operation,
                    "plane": self.plane, "section_axis": self.section_axis,
                    "profile_types": self.profile_types, "line": self.line,
                    "column": self.column, "variable_chain": self.variable_chain,
                    "parameter_kind": self.parameter_kind,
                    "profiles": [{"profile_id": 0, "type": "ellipse", "line": 4, "column": 5}],
                }

        universal = types.ModuleType("cadio.universal")
        universal.extract_cut_features = lambda source: [FakeCut()]
        # Model-source rewrite mirrors the production parameterizer's circle
        # to determinant-one ellipse transform, while all geometry work below
        # is performed by real CadQuery/OpenCascade.
        def parameterize(source, features, **kwargs):
            replacement = (
                ".ellipse(4 * math.exp(cadio_aspect_0), "
                "4 * math.exp(-cadio_aspect_0))"
            )
            return source.replace(".circle(4)", replacement)

        universal._parameterize = parameterize

        def execute(source):
            namespace = {"cq": cq, "math": math}
            exec(compile(source, "<real-cadquery-integration>", "exec"), namespace, namespace)
            result = namespace.get("result")
            if isinstance(result, cq.Workplane):
                vals = result.vals()
                if len(vals) != 1:
                    raise ValueError(f"Expected one shape; got {len(vals)}")
                result = vals[0]
            if not isinstance(result, cq.Shape) or not result.isValid() or not result.Solids():
                raise ValueError("Invalid real CadQuery result")
            return result

        def bbox_tuple(shape):
            bb = shape.BoundingBox()
            return (bb.xmin, bb.xmax, bb.ymin, bb.ymax, bb.zmin, bb.zmax)

        def section_measure(shape, section_axis, bending_axis, *, stations=5, clearance_stations=21):
            bb = shape.BoundingBox()
            low, high = bb.zmin, bb.zmax
            axis_index = {"X": 1, "Y": 2, "Z": 3}[bending_axis]
            records = []
            clearances = []
            for fraction in (0.2, 0.5, 0.8):
                z = low + fraction * (high - low)
                plane = cq.Plane(origin=(0.0, 0.0, z), normal=(0.0, 0.0, 1.0))
                section = cq.Workplane(plane).add(shape).section()
                wires = section.wires().vals()
                if len(wires) < 2:
                    raise ValueError(f"Expected outer contour and hole; found {len(wires)} wires")
                faces = [cq.Face.makeFromWires(wire) for wire in wires]
                outer_index = max(range(len(wires)), key=lambda index: faces[index].Area())
                outer = wires[outer_index]
                holes = [wire for index, wire in enumerate(wires) if index != outer_index]
                face = cq.Face.makeFromWires(outer, holes)
                props = GProp_GProps()
                BRepGProp.SurfaceProperties_s(face.wrapped, props)
                inertia = float(props.MatrixOfInertia().Value(axis_index, axis_index))
                records.append({"station_fraction": fraction, "inertia_mm4": inertia,
                                "area_mm2": float(props.Mass()), "loop_count": len(wires)})
                distance = BRepExtrema_DistShapeShape(outer.wrapped, holes[0].wrapped)
                distance.Perform()
                if not distance.IsDone():
                    raise ValueError("Could not measure real B-Rep wall clearance")
                clearances.append(float(distance.Value()))
            mean = sum(item["inertia_mm4"] for item in records) / len(records)
            return mean, records, min(clearances)

        class RealSnapshot:
            def __init__(self, shape):
                if not shape.isValid() or shape.Volume() <= 0:
                    raise ValueError("Invalid B-Rep snapshot")
                self._shape = shape
                self.bbox = bbox_tuple(shape)
                self.volume_mm3 = float(shape.Volume())
                self.solid_count = len(shape.Solids())

            @classmethod
            def capture(cls, shape):
                return cls(shape)

            def volume_relative_delta(self, other):
                return abs(other.volume_mm3 - self.volume_mm3) / max(abs(self.volume_mm3), 1.0)

            def max_bbox_delta(self, other):
                return max(abs(a - b) for a, b in zip(self.bbox, other.bbox))

            def diagnostics(self):
                return {"volume_mm3": self.volume_mm3, "bbox": list(self.bbox),
                        "solid_count": self.solid_count, "brep_valid": True}

        math_core = types.ModuleType("cadio.math_core")
        math_core.__path__ = []
        snapshot_module = types.ModuleType("cadio.math_core.geometry_snapshot")
        snapshot_module.GeometrySnapshot = RealSnapshot
        universal._execute = execute
        universal._bbox_tuple = bbox_tuple
        universal._section_measure = section_measure

        # Use the real production measurement implementation on real B-Reps.
        # The adapter module remains mocked only for feature discovery and
        # source parameterization.
        from cadio.universal import (
            _section_measure_detailed as production_section_measure_detailed,
        )
        universal._section_measure_detailed = production_section_measure_detailed

        modules = {
            "cadio.universal": universal,
            "cadio.math_core": math_core,
            "cadio.math_core.geometry_snapshot": snapshot_module,
        }
        source = """import cadquery as cq
import math
tool = cq.Workplane("XY").circle(4).extrude(40, both=True)
result = cq.Workplane("XY").box(100, 50, 20).cut(tool)
"""

        from cadio.features.universal_cut import UniversalCutFeatureAdapter
        from cadio.nextgen import (
            CadQuerySectionEvaluator, ConstraintSpec, ObjectiveSpec,
            OptimizationProblem, TaskSpec, design_variables_for_features,
        )

        adapter = UniversalCutFeatureAdapter()
        with patch.dict("sys.modules", modules):
            features = adapter.discover(source)
            task = TaskSpec(
                objective=ObjectiveSpec(
                    metric="min_section_inertia_mm4", axis="Y", section_axis="Z",
                    aggregation="minimum",
                ),
                variables=design_variables_for_features(adapter, features),
                constraints=(ConstraintSpec(
                    "sampled_wall", "min_sampled_clearance_mm", ">=", 2.0, unit="mm",
                ),),
            )
            evaluator = CadQuerySectionEvaluator(source, features, adapter, task)
            baseline = evaluator.baseline_evaluation()
            self.assertTrue(baseline.valid, baseline.diagnostics)
            problem = OptimizationProblem(task, evaluator)
            result = problem.solve(method="SLSQP", max_iterations=25)
            best_shape = evaluator.build_shape(result.design)
            self.assertTrue(best_shape.isValid())
            self.assertEqual(len(best_shape.Solids()), 1)

        self.assertTrue(result.feasible, result.message)
        self.assertGreater(result.objective_value, result.baseline_objective_value)
        self.assertLess(result.design["cut_profile_0_aspect_log"], 0.0)


class ProductionUniversalPipelineTests(unittest.TestCase):
    def test_existing_universal_ast_parameterizer_drives_nextgen_on_real_cadquery(self):
        try:
            import cadquery as cq  # noqa: F401
            from cadio.universal import extract_cut_features, _parameterize, _execute, _section_measure
            from cadio.math_core.geometry_snapshot import GeometrySnapshot  # noqa: F401
        except Exception as exc:
            self.skipTest(f"Existing CADio Universal/CadQuery pipeline is unavailable: {exc}")

        from cadio.features.universal_cut import UniversalCutFeatureAdapter
        from cadio.nextgen import (
            CadQuerySectionEvaluator, ConstraintSpec, ObjectiveSpec,
            OptimizationProblem, TaskSpec, design_variables_for_features,
        )

        source = """import cadquery as cq
tool = cq.Workplane("XY").circle(4).extrude(40, both=True)
result = cq.Workplane("XY").box(100, 50, 20).cut(tool)
"""
        adapter = UniversalCutFeatureAdapter()
        features = adapter.discover(source)
        self.assertEqual(len(features), 1)
        variables = design_variables_for_features(adapter, features)
        self.assertEqual(len(variables), 1)

        task = TaskSpec(
            objective=ObjectiveSpec(
                metric="min_section_inertia_mm4", axis="Y", section_axis="Z",
                aggregation="minimum",
            ),
            variables=variables,
            constraints=(ConstraintSpec(
                "wall", "min_sampled_clearance_mm", ">=", 2.0, unit="mm",
            ),),
        )
        evaluator = CadQuerySectionEvaluator(
            source, features, adapter, task,
            objective_stations=3, clearance_stations=3,
        )
        baseline = evaluator.baseline_evaluation()
        self.assertTrue(baseline.valid, baseline.diagnostics)
        problem = OptimizationProblem(task, evaluator)
        result = problem.solve(method="SLSQP", max_iterations=12)
        self.assertTrue(result.feasible, result.message)
        self.assertGreater(result.objective_value, result.baseline_objective_value)
        self.assertLess(result.design[variables[0].name], 0.0)
        final_shape = evaluator.build_shape(result.design)
        self.assertTrue(final_shape.isValid())
        self.assertEqual(len(final_shape.Solids()), 1)
