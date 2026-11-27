from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from webapp.compatibility import inspect_cadquery_code, validate_source
from webapp.server import app, prepare_known_row


ALIAS_MODEL = '''import cadquery as cq
wp1 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp2 = wp1.circle(58)
wp3 = wp2.extrude(123)
wp4 = cq.Workplane('YZ', origin=(-54, 0, 0))
wp5 = wp4.circle(23)
wp6 = wp5.extrude(123)
wp7 = wp3.cut(wp6)
result = wp7
'''

DIRECT_MODEL = '''import cadquery as cq
base = cq.Workplane('XY').rect(100, 80).extrude(120)
result = base.cut(cq.Workplane('XY').center(0, 0).circle(12).extrude(122, both=True))
'''


ROW32_CODE = """import cadquery as cq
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
"""

class CompatibilityTests(unittest.TestCase):
    def test_alias_chain_is_traced_through_cut_operand(self) -> None:
        report = inspect_cadquery_code(ALIAS_MODEL)
        self.assertTrue(report["parse_ok"])
        self.assertEqual(report["cut_operations"], 1)
        self.assertEqual(report["profile_count"], 1)
        profile = report["profiles"][0]
        self.assertEqual(profile["type"], "circle")
        self.assertEqual(profile["variable_chain"], ["wp6", "wp5", "wp4"])
        self.assertEqual(profile["center_local"], [0.0, 0.0])
        self.assertFalse(report["likely_agent_compatible"])
        self.assertTrue(report["potentially_adaptable"])

    def test_direct_xy_profile_matches_current_core_contract(self) -> None:
        report = inspect_cadquery_code(DIRECT_MODEL)
        self.assertEqual(report["profile_count"], 1)
        self.assertTrue(report["likely_agent_compatible"])

    def test_cadevolve_cutblind_receiver_profile_is_reported_by_static_inspector(self) -> None:
        source = "\n".join([
            "import cadquery as cq",
            "wp1 = cq.Workplane('XY')",
            "wp2 = wp1.box(89, 200, 10)",
            "wp3 = wp2.faces('>Z')",
            "wp4 = wp3.workplane()",
            "wp5 = wp4.rect(89, 15)",
            "wp6 = wp5.cutBlind(3)",
            "result = wp6",
        ])
        report = inspect_cadquery_code(source)
        self.assertEqual(report["profile_types"], ["rect"])
        self.assertEqual(report["cut_types"], ["cutBlind"])
        self.assertFalse(report["likely_agent_compatible"])

    def test_profile_outside_cut_is_not_reported_as_hole(self) -> None:
        report = inspect_cadquery_code("import cadquery as cq\nresult = cq.Workplane('XY').circle(12).extrude(20)")
        self.assertEqual(report["profile_count"], 0)

    def test_dangerous_import_is_rejected_by_preflight(self) -> None:
        with self.assertRaises(ValueError):
            validate_source("import subprocess\nresult = None")

    def test_oversized_code_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            validate_source("#" + "x" * 200_001)

    def test_known_row_32_adapter_is_applied_only_to_selected_row(self) -> None:
        snippet = "\n".join([
            "import cadquery as cq",
            "wp4 = cq.Workplane('YZ', origin=(-54, 0, 0))",
            "wp5 = wp4.circle(23)",
            "wp6 = wp5.extrude(123)",
            "wp7 = wp3.cut(wp6)",
            "result = wp54",
        ])
        adapted, note = prepare_known_row(snippet, 32)
        self.assertIsNotNone(note)
        self.assertIn(".center(0.0, 0.0)", adapted)
        self.assertIn("result = wp54.rotate((0, 0, 0), (1, 1, 1), -120)", adapted)
        unchanged, unchanged_note = prepare_known_row(snippet, 33)
        self.assertEqual(unchanged, snippet)
        self.assertIsNone(unchanged_note)


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)

    def test_health_and_diagnostics_routes(self) -> None:
        health = self.client.get('/api/health')
        self.assertEqual(health.status_code, 200)
        self.assertEqual(self.client.get('/api/diagnostics').status_code, 200)
        self.assertEqual(self.client.get('/api/capabilities').status_code, 200)
        self.assertEqual(health.headers.get('x-content-type-options'), 'nosniff')

    def test_untrusted_host_header_is_rejected(self) -> None:
        response = self.client.get('/api/health', headers={'host': 'unexpected.example'})
        self.assertEqual(response.status_code, 400)

    def test_preview_requires_explicit_execution_confirmation(self) -> None:
        response = self.client.post('/api/preview', json={
            'code': "import cadquery as cq\nresult = cq.Workplane('XY').box(10, 8, 6)"
        })
        self.assertEqual(response.status_code, 400)

    def test_preview_builds_real_cadquery_brep_and_stl(self) -> None:
        response = self.client.post('/api/preview', json={
            'code': "import cadquery as cq\nresult = cq.Workplane('XY').box(10, 8, 6)",
            'confirm_execution': True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertTrue(payload['metrics']['valid'])
        self.assertEqual(payload['metrics']['solids'], 1)
        self.assertAlmostEqual(payload['metrics']['volume_mm3'], 480.0, places=4)
        mesh = self.client.get(payload['mesh_url'])
        self.assertEqual(mesh.status_code, 200)
        self.assertGreater(len(mesh.content), 100)

    def test_cadevolve_row32_adapter_rebuilds_the_real_model(self) -> None:
        adapted, note = prepare_known_row(ROW32_CODE, 32)
        self.assertIsNotNone(note)
        response = self.client.post('/api/preview', json={
            'code': adapted,
            'confirm_execution': True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        metrics = response.json()['metrics']
        self.assertTrue(metrics['valid'])
        self.assertEqual(metrics['solids'], 1)
        self.assertAlmostEqual(metrics['volume_mm3'], 1_736_764.9898, delta=1.0)
        self.assertGreater(metrics['faces'], 10)
        self.assertGreater(metrics['stl_bytes'], 60_000)

    def test_analyze_reports_security_boundary(self) -> None:
        response = self.client.post('/api/analyze', json={'code': ALIAS_MODEL})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['preflight_passed'])
        self.assertIn('не является песочницей', payload['security_note'])
        self.assertTrue(payload['analysis']['potentially_adaptable'])


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromModule(__import__(__name__))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
