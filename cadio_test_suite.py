from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from cadio.beam import make_canonical_case, optimize_case, optimize_source_rectangular_beam, _validate_brep
from cadio.extract import extract_rectangular_beam, inspect_source
from cadio.task import interpret_prompt
from webapp.server import app, prepare_known_row


CANONICAL_SOURCE = '''import cadquery as cq
base = cq.Workplane("XY").box(40, 60, 200)
void = cq.Workplane("XY").rect(34, 1800/34).extrude(201, both=True)
result = base.cut(void)
'''

# Exact normalized_code returned by the CADEvolve Dataset Viewer API at row_idx=32.
CADEVOLVE_ROW32 = '''import cadquery as cq
wp1 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp2 = wp1.circle(58)
wp3 = wp2.extrude(123)
wp4 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp5 = wp4.circle(23)
wp6 = wp5.extrude(123)
wp7 = wp3.cut(wp6)
wp8 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp9 = wp8.circle(100)
wp10 = wp9.circle(58)
wp11 = wp10.extrude(15, both=True)
wp12 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp13 = wp12.polyline([[58, 0], [41, 41], [92, 38]])
wp14 = wp13.close()
wp15 = wp14.extrude(15, both=True)
wp16 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp17 = wp16.polyline([[41, 41], [0, 58], [38, 92]])
wp18 = wp17.close()
wp19 = wp18.extrude(15, both=True)
wp20 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp21 = wp20.polyline([[0, 58], [-41, 41], [-38, 92]])
wp22 = wp21.close()
wp23 = wp22.extrude(15, both=True)
wp24 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp25 = wp24.polyline([[-41, 41], [-58, 0], [-92, 38]])
wp26 = wp25.close()
wp27 = wp26.extrude(15, both=True)
wp28 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp29 = wp28.polyline([[-58, 0], [-41, -41], [-92, -38]])
wp30 = wp29.close()
wp31 = wp30.extrude(15, both=True)
wp32 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp33 = wp32.polyline([[-41, -41], [0, -58], [-38, -92]])
wp34 = wp33.close()
wp35 = wp34.extrude(15, both=True)
wp36 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp37 = wp36.polyline([[0, -58], [41, -41], [38, -92]])
wp38 = wp37.close()
wp39 = wp38.extrude(15, both=True)
wp40 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp41 = wp40.polyline([[41, -41], [58, 0], [92, -38]])
wp42 = wp41.close()
wp43 = wp42.extrude(15, both=True)
wp44 = wp15.union(wp19)
wp45 = wp44.union(wp23)
wp46 = wp45.union(wp27)
wp47 = wp46.union(wp31)
wp48 = wp47.union(wp35)
wp49 = wp48.union(wp39)
wp50 = wp49.union(wp43)
wp51 = wp11.union(wp50)
wp52 = wp7.union(wp51)
wp53 = wp52.edges('>Z')
wp54 = wp53.fillet(3)
result = wp54
'''


# AST-valid excerpt from CADEvolve viewer record src_0bb48d0c600be71a.
# The original row continues after this excerpt; this snippet is only used for
# static recognition of sketches chained directly to cutBlind/cutThruAll.
CADEVOLVE_CUTBLIND_EXCERPT = '''import cadquery as cq
wp1 = cq.Workplane('XY')
wp2 = wp1.box(89, 200, 10)
wp3 = wp2.faces('>Z')
wp4 = wp3.workplane()
wp5 = wp4.rect(89, 15)
wp6 = wp5.cutBlind(3)
wp7 = wp6.faces('>Z')
wp8 = wp7.workplane()
wp9 = wp8.pushPoints([[-44, 0], [0, 0], [44, 0]])
wp10 = wp9.circle(3)
wp11 = wp10.cutThruAll()
result = wp11
'''


# AST-valid excerpts from CADEvolve viewer rows src_012d9ff4b9c49736 and
# src_2f97a3adeeb74225, respectively (revolve/circle and polyline cutter).
CADEVOLVE_REVOLVE_EXCERPT = '''import cadquery as cq
wp1 = cq.Workplane('XZ')
wp2 = wp1.moveTo(63, 0)
wp3 = wp2.circle(37)
wp4 = wp3.revolve(360)
wp5 = cq.Workplane('XZ')
wp6 = wp5.moveTo(63, 0)
wp7 = wp6.circle(32)
wp8 = wp7.revolve(360)
wp9 = wp4.cut(wp8)
result = wp9
'''

CADEVOLVE_POLYLINE_EXCERPT = '''import cadquery as cq
wp1 = cq.Workplane('XZ')
wp2 = wp1.moveTo(64, 0)
wp3 = wp2.circle(34)
wp4 = wp3.revolve(338, [0, 0, 0], [0, 1, 0])
wp5 = cq.Workplane('XY')
wp6 = wp5.polyline([[98, -11], [64, 0], [98, 11]])
wp7 = wp6.close()
wp8 = wp7.extrude(68)
wp9 = wp8.translate([0, 0, -34])
wp10 = wp4.cut(wp9)
result = wp10
'''


class PromptAndExtractionTests(unittest.TestCase):
    def test_prompt_maps_inertia_axis_material_and_min_wall(self):
        task = interpret_prompt("Максимизировать изгибную жёсткость относительно горизонтальной оси X, сохранить количество материала, минимальная толщина стенки 2 мм.")
        self.assertEqual(task.objective, "maximize_Ix")
        self.assertTrue(task.preserve_material)
        self.assertEqual(task.min_wall_mm, 2.0)
        self.assertFalse(task.unsupported_requirements)

    def test_prompt_flags_fea_as_not_implemented(self):
        task = interpret_prompt("Уменьшить напряжения и прогиб при нагрузке 2 кН.")
        self.assertTrue(task.unsupported_requirements)

    def test_prompt_understands_preserve_amount_and_axis_y(self):
        task = interpret_prompt("Максимизировать Iy, сохранить количество материала, минимальная толщина стенки 3 мм.")
        self.assertEqual(task.bending_axis, "Y")
        self.assertTrue(task.preserve_material)
        self.assertEqual(task.min_wall_mm, 3.0)
        self.assertFalse(any("сохраняются по умолчанию" in x for x in task.defaults_used))

    def test_prompt_rejects_minimization_of_inertia_instead_of_silently_maximizing(self):
        task = interpret_prompt("Минимизировать момент инерции относительно X.")
        self.assertTrue(any("только максимизацию" in x for x in task.unsupported_requirements))

    def test_extract_rectangular_beam_follows_variable_alias_and_arithmetic(self):
        model = extract_rectangular_beam(CANONICAL_SOURCE)
        self.assertEqual((model.width_mm, model.height_mm, model.length_mm), (40.0, 60.0, 200.0))
        self.assertEqual(len(model.voids), 1)
        self.assertAlmostEqual(model.voids[0].area_mm2, 1800.0)

    def test_other_cad_topology_is_not_silently_dropped(self):
        source = CANONICAL_SOURCE.replace("result = base.cut(void)", "result = base.cut(void).edges().fillet(2)")
        with self.assertRaisesRegex(ValueError, "дополнительные CAD-операции"):
            extract_rectangular_beam(source)

    def test_numeric_assignments_are_resolved_for_outer_dimensions_and_tools(self):
        source = '''import cadquery as cq
B = 40
H = 60
L = 200
W = 34
A = 1800
base = cq.Workplane("XY").box(B, H, L)
void = cq.Workplane("XY").rect(W, A / W).extrude(L + 2, both=True)
result = base.cut(void)
'''
        model = extract_rectangular_beam(source)
        self.assertEqual((model.width_mm, model.height_mm, model.length_mm), (40.0, 60.0, 200.0))
        self.assertEqual(len(model.voids), 1)
        self.assertAlmostEqual(model.voids[0].width_mm, 34.0)
        self.assertAlmostEqual(model.voids[0].height_mm, 1800.0 / 34.0)
        self.assertTrue(inspect_source(source)["potentially_parameterizable_rectangular_beam"])

    def test_unused_profile_is_not_silently_dropped(self):
        source = CANONICAL_SOURCE + "unused = cq.Workplane('XY').circle(3)\n"
        with self.assertRaisesRegex(ValueError, "дополнительные CAD-операции|профили вне распознанных"):
            extract_rectangular_beam(source)

    def test_translated_outer_solid_is_rejected_by_brep_contract(self):
        from cadio.beam import BeamCase
        case = BeamCase("translated", 40.0, 60.0, 200.0, 2.0,
                        [{"area_mm2": 1800.0, "initial_width_mm": 34.0, "center_x_mm": 0.0, "center_y_mm": 0.0}])
        source = '''import cadquery as cq
base = cq.Workplane("XY").box(40, 60, 200).translate((5, 0, 0))
void = cq.Workplane("XY").rect(34, 1800/34).extrude(201, both=True)
result = base.cut(void)
'''
        with self.assertRaisesRegex(ValueError, "Положение внешнего тела"):
            _validate_brep(case, source, expected_volume=120000.0)

    def test_cadevolve_row32_is_classified_but_not_misrepresented_as_beam_family(self):
        report = inspect_source(CADEVOLVE_ROW32)
        self.assertTrue(report["parse_ok"])
        self.assertEqual(report["profile_types"], ["circle"])
        self.assertFalse(report["potentially_parameterizable_rectangular_beam"])
        with self.assertRaises(ValueError):
            extract_rectangular_beam(CADEVOLVE_ROW32)

    def test_cadevolve_cutblind_and_cutthruall_sketches_are_visible_to_ast_audit(self):
        report = inspect_source(CADEVOLVE_CUTBLIND_EXCERPT)
        self.assertTrue(report["parse_ok"])
        self.assertEqual(report["profile_types"], ["circle", "rect"])
        self.assertIn("cutBlind", report["feature_counts"])
        self.assertIn("cutThruAll", report["feature_counts"])
        self.assertFalse(report["potentially_parameterizable_rectangular_beam"])

    def test_cadevolve_revolve_circle_cut_is_classified_without_unsafe_rewrite(self):
        report = inspect_source(CADEVOLVE_REVOLVE_EXCERPT)
        self.assertTrue(report["parse_ok"])
        self.assertEqual(report["profile_types"], ["circle"])
        self.assertIn("revolve", report["feature_counts"])
        self.assertFalse(report["potentially_parameterizable_rectangular_beam"])

    def test_cadevolve_polyline_cut_tool_is_classified_as_complex_geometry(self):
        report = inspect_source(CADEVOLVE_POLYLINE_EXCERPT)
        self.assertTrue(report["parse_ok"])
        self.assertEqual(report["profile_types"], ["polyline"])
        self.assertIn("revolve", report["feature_counts"])
        self.assertIn("translate", report["feature_counts"])
        self.assertFalse(report["potentially_parameterizable_rectangular_beam"])


class OptimizationTests(unittest.TestCase):
    def test_canonical_analytic_optimum_and_real_cad_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = optimize_case(make_canonical_case(), tmp, steps=120, objective_mode="cad")
        self.assertAlmostEqual(result["optimized"]["widths_mm"][0], 36.0, places=4)
        self.assertAlmostEqual(result["optimized"]["heights_mm"][0], 50.0, places=4)
        self.assertAlmostEqual(result["optimized"]["objective_exact_mm4"], 345000.0, places=2)
        self.assertAlmostEqual(result["optimized"]["objective_cad_mm4"], 345000.0, delta=1.0)
        self.assertAlmostEqual(result["volume_change_percent"], 0.0, places=6)
        self.assertTrue(result["valid_brep"])
        self.assertTrue(result["wall_constraints_satisfied"])

    def test_projected_adam_reaches_canonical_optimum(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = optimize_case(make_canonical_case(), tmp, steps=250, objective_mode="exact", optimizer_method="ProjectedAdam")
        self.assertAlmostEqual(result["optimized"]["widths_mm"][0], 36.0, places=4)
        self.assertAlmostEqual(result["optimized"]["objective_exact_mm4"], 345000.0, places=1)
        self.assertEqual(result["optimizer"]["method"], "ProjectedAdam")

    def test_optional_vertical_offset_is_projected_while_material_stays_fixed(self):
        from cadio.beam import BeamCase
        case = BeamCase("offset_case", 40.0, 60.0, 200.0, 2.0,
                        [{"area_mm2": 1800.0, "initial_width_mm": 34.0, "center_x_mm": 0.0, "center_y_mm": 0.5}])
        with tempfile.TemporaryDirectory() as tmp:
            result = optimize_case(case, tmp, steps=120, objective_mode="exact", optimize_offsets=True)
        self.assertAlmostEqual(result["optimized"]["y_offsets_mm"][0], 0.0, delta=0.02)
        self.assertAlmostEqual(result["volume_change_percent"], 0.0, delta=1e-6)
        self.assertTrue(result["wall_constraints_satisfied"])

    def test_source_code_path_optimizes_semantically_extracted_geometry(self):
        task = interpret_prompt("Максимизировать момент инерции относительно оси X, сохранить материал, минимальная толщина стенки 2 мм.")
        with tempfile.TemporaryDirectory() as tmp:
            result = optimize_source_rectangular_beam(CANONICAL_SOURCE, task, tmp, steps=100, objective_mode="exact")
            self.assertAlmostEqual(result["optimized"]["widths_mm"][0], 36.0, places=4)
            self.assertAlmostEqual(result["optimized"]["heights_mm"][0], 50.0, places=4)
            self.assertTrue((Path(tmp) / "best.step").exists())
            self.assertTrue((Path(tmp) / "best.py").exists())


class CadioApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_cadio_workspace_route(self):
        response = self.client.get('/cadio')
        self.assertEqual(response.status_code, 200)
        self.assertIn('CADio', response.text)

    def test_interpret_route_reports_supported_family(self):
        response = self.client.post('/api/cadio/interpret', json={"code": CANONICAL_SOURCE, "prompt": "Максимизировать Ix, сохранить материал, минимальная толщина стенки 2 мм."})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertTrue(payload['optimization_supported'])
        self.assertEqual(payload['analysis']['rectangular_beam']['void_count'], 1)

    def test_optimize_route_requires_explicit_execution_confirmation(self):
        response = self.client.post('/api/cadio/optimize', json={"code": CANONICAL_SOURCE, "prompt": "Максимизировать Ix, сохранить материал.", "confirm_execution": False})
        self.assertEqual(response.status_code, 400)


    def test_optimize_route_runs_end_to_end_after_confirmation(self):
        import webapp.server as server
        with tempfile.TemporaryDirectory() as tmp:
            with patch("webapp.server.RUNS_DIR", Path(tmp)):
                response = self.client.post('/api/cadio/optimize', json={
                    "code": CANONICAL_SOURCE,
                    "prompt": "Максимизировать момент инерции относительно оси X, сохранить материал, минимальная толщина стенки 2 мм.",
                    "confirm_execution": True,
                    "steps": 80,
                    "objective_mode": "cad",
                })
                self.assertEqual(response.status_code, 200, response.text)
                payload = response.json()
                self.assertTrue(payload["verification"]["valid_brep"])
                self.assertTrue(payload["verification"]["material_volume_preserved"])
                self.assertAlmostEqual(payload["report"]["optimized"]["objective_cad_mm4"], 345000.0, delta=1.0)
                self.assertTrue((Path(tmp) / payload["session_id"] / "best.step").exists())

    def test_dataset_search_route_uses_huggingface_search_api(self):
        fake_payload = {"rows": [{"row_idx": 123, "row": {"source_id": "src_search", "normalized_archive_member_path": "sample.py", "source_feature_tags": ["void_cut"]}}], "num_rows_total": 1}
        with patch("webapp.server.hf_get", return_value=fake_payload) as mocked:
            response = self.client.get("/api/search", params={"q": "cutBlind", "length": 5})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["results"][0]["row_index"], 123)
        self.assertEqual(mocked.call_args.args[0], "search")

    def test_dataset_audit_uses_real_row32_without_executing(self):
        fake_rows = {32: {"row": {"source_id": "src_850b15f15f99865e", "normalized_archive_member_path": "row32.py", "source_feature_tags": ["void_cut"]}, "code": CADEVOLVE_ROW32}}
        with patch("webapp.server.get_dataset_rows", return_value=fake_rows):
            response = self.client.post('/api/cadio/dataset-audit', json={"start_row": 32, "count": 1})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data["executed_python"])
        self.assertEqual(data["summary"]["rows_received"], 1)
        self.assertEqual(data["items"][0]["profile_types"], ["circle"])
        self.assertFalse(data["items"][0]["cadio_rectangular_beam_supported"])


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(__import__(__name__))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
