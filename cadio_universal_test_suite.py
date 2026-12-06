from __future__ import annotations

import ast
import math
import tempfile
import unittest

import cadquery as cq

from cadio.construction_graph import build_construction_graph
from cadio.universal import (
    _assignments,
    _execute,
    _numeric,
    _parameterize,
    _section_measure,
    _wire_distance,
    extract_cut_features,
    inspect_cut_features,
    interpret_universal_prompt,
    optimize_cut_features,
)
from cadio_test_suite import CADEVOLVE_ROW32


BASE = 'import cadquery as cq\nbase = cq.Workplane("XY").box(100, 80, 60)\n{tool}\nresult = base.cut(tool)\n'
PROFILE_TOOLS = {
    "circle": 'tool = cq.Workplane("XY").circle(8).extrude(61, both=True)',
    "rect": 'tool = cq.Workplane("XY").rect(20, 10).extrude(61, both=True)',
    "ellipse": 'tool = cq.Workplane("XY").ellipse(12, 6).extrude(61, both=True)',
    "slot2D": 'tool = cq.Workplane("XY").slot2D(24, 8, 0).extrude(61, both=True)',
    "polygon": 'tool = cq.Workplane("XY").polygon(6, 20).extrude(61, both=True)',
    "polyline": 'tool = cq.Workplane("XY").polyline([(-10,-6),(10,-6),(8,6),(-8,6)]).close().extrude(61, both=True)',
    "spline": 'tool = cq.Workplane("XY").spline([(-10,0),(-5,-8),(5,-8),(10,0),(5,8),(-5,8)], periodic=True).close().extrude(61, both=True)',
    "arc": 'tool = cq.Workplane("XY").moveTo(-10,-5).threePointArc((0,-10),(10,-5)).lineTo(10,5).threePointArc((0,10),(-10,5)).close().extrude(61, both=True)',
}


class ProfileFamilyTests(unittest.TestCase):
    def _assert_rewritten_brep(self, name: str, tool: str) -> None:
        source = BASE.format(tool=tool)
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["parse_ok"], name)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        features = extract_cut_features(source)
        self.assertTrue(features)
        params = {f"cadio_aspect_{pid}": 0.1
                  for feature in features for pid in feature.profile_ids.values()}
        rewritten = _parameterize(source, features)
        initial = _execute(source)
        changed = _execute(rewritten, params)
        self.assertTrue(initial.isValid(), name)
        self.assertTrue(changed.isValid(), name)
        self.assertEqual(len(changed.Solids()), 1, name)
        relative_volume_change = abs(changed.Volume() / initial.Volume() - 1.0)
        self.assertLess(relative_volume_change, 5e-4, f"{name}: {relative_volume_change}")

    def test_reused_tool_name_is_resolved_at_each_cut(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 60)
tool = cq.Workplane("XY").circle(8).extrude(61, both=True)
result = base.cut(tool)
tool = cq.Workplane("XY").rect(20, 10).extrude(61, both=True)
result = result.cut(tool)
"""
        features = extract_cut_features(source)
        self.assertEqual(len(features), 2)
        self.assertEqual(features[0].profile_types, ["circle"])
        self.assertEqual(features[1].profile_types, ["rect"])
        self.assertEqual(
            [[call.lineno for call in feature.profile_calls] for feature in features],
            [[3], [5]],
        )

    def test_circle(self): self._assert_rewritten_brep("circle", PROFILE_TOOLS["circle"])
    def test_rectangle(self): self._assert_rewritten_brep("rect", PROFILE_TOOLS["rect"])
    def test_ellipse(self): self._assert_rewritten_brep("ellipse", PROFILE_TOOLS["ellipse"])
    def test_slot(self): self._assert_rewritten_brep("slot2D", PROFILE_TOOLS["slot2D"])
    def test_polygon(self): self._assert_rewritten_brep("polygon", PROFILE_TOOLS["polygon"])
    def test_polyline(self): self._assert_rewritten_brep("polyline", PROFILE_TOOLS["polyline"])
    def test_spline_affine_fallback(self): self._assert_rewritten_brep("spline", PROFILE_TOOLS["spline"])
    def test_arc_affine_fallback(self): self._assert_rewritten_brep("arc", PROFILE_TOOLS["arc"])

    def test_rotated_ellipse_affine_fallback(self):
        self._assert_rewritten_brep("rotated ellipse", 'tool = cq.Workplane("XY").ellipse(12, 6, 30).extrude(61, both=True)')

    def test_diagonal_slot_affine_fallback(self):
        self._assert_rewritten_brep("diagonal slot", 'tool = cq.Workplane("XY").slot2D(24, 8, 35).extrude(61, both=True)')

    def test_variable_point_list_affine_fallback(self):
        source = "\n".join([
            'import cadquery as cq',
            'base=cq.Workplane("XY").box(100,80,60)',
            'points=[(-10,-6),(10,-6),(8,6),(-8,6)]',
            'tool=cq.Workplane("XY").polyline(points).close().extrude(61,both=True)',
            'result=base.cut(tool)',
            ''
        ])
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        features = extract_cut_features(source)
        rewritten = _parameterize(source, features)
        original = _execute(source)
        changed = _execute(rewritten, {f"cadio_aspect_{pid}": 0.1 for f in features for pid in f.profile_ids.values()})
        self.assertTrue(changed.isValid())
        self.assertLess(abs(changed.Volume()/original.Volume()-1), 5e-4)

    def test_profile_angle_uses_value_at_construction_time(self):
        source = """import cadquery as cq
angle = 45
base = cq.Workplane("XY").box(100, 80, 60)
tool = cq.Workplane("XY").ellipse(12, 6, angle).extrude(61, both=True)
angle = 0
result = base.cut(tool)
"""
        features = extract_cut_features(source)
        self.assertEqual(len(features), 1)
        self.assertEqual(features[0].profile_types, ["ellipse"])

        rewritten = _parameterize(source, features)
        self.assertIn("cadio_affine_cut_tool((", rewritten)

        original = _execute(source)
        params = {
            f"cadio_aspect_{pid}": 0.1
            for feature in features
            for pid in feature.profile_ids.values()
        }
        changed = _execute(rewritten, params)
        self.assertTrue(changed.isValid())
        self.assertEqual(len(changed.Solids()), 1)
        self.assertLess(abs(changed.Volume()/original.Volume()-1), 5e-4)

    def test_reassigned_point_list_is_resolved_at_each_cut(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
points = [(-8,-5),(8,-5),(7,5),(-7,5)]
tool = cq.Workplane("XY").center(-25,0).polyline(points).close().extrude(61,both=True)
result = base.cut(tool)
points = [(-6,-9),(6,-9),(6,9),(-6,9)]
tool = cq.Workplane("XY").center(25,0).polyline(points).close().extrude(61,both=True)
result = result.cut(tool)
"""
        features = extract_cut_features(source)
        self.assertEqual(len(features), 2)
        self.assertEqual([f.profile_types for f in features], [["polyline"], ["polyline"]])

        rewritten = _parameterize(source, features)
        params = {
            f"cadio_aspect_{pid}": 0.1
            for feature in features
            for pid in feature.profile_ids.values()
        }
        initial = _execute(source)
        changed = _execute(rewritten, params)
        self.assertTrue(changed.isValid())
        self.assertEqual(len(changed.Solids()), 1)
        self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)

    def test_helper_function_keyword_defaults_and_arithmetic(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
def make_tool(diameter, x, factor=1.0):
    radius = diameter * factor / 2.0
    profile = cq.Workplane("XY").center(x, 0).circle(radius)
    return profile.extrude(61, both=True)
tool1 = make_tool(diameter=16, x=-25, factor=1.0)
result = base.cut(tool1)
tool2 = make_tool(12, 25)
result = result.cut(tool2)
"""
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        features = extract_cut_features(source)
        self.assertEqual(len(features), 2)
        self.assertEqual([f.profile_types for f in features], [["circle"], ["circle"]])

        rewritten = _parameterize(source, features)
        initial = _execute(source)
        params = {
            f"cadio_aspect_{pid}": 0.1
            for feature in features
            for pid in feature.profile_ids.values()
        }
        changed = _execute(rewritten, params)
        self.assertTrue(changed.isValid())
        self.assertEqual(len(changed.Solids()), 1)
        self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)

    def test_helper_function_multiple_calls_with_dynamic_arguments(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
def make_tool(radius, x):
    profile = cq.Workplane("XY").center(x, 0).circle(radius)
    return profile.extrude(61, both=True)
tool1 = make_tool(8, -25)
result = base.cut(tool1)
tool2 = make_tool(6, 25)
result = result.cut(tool2)
"""
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        features = extract_cut_features(source)
        self.assertEqual(len(features), 2)
        self.assertEqual([f.profile_types for f in features], [["circle"], ["circle"]])

        profile_ids = {
            pid for feature in features for pid in feature.profile_ids.values()
        }
        self.assertEqual(len(profile_ids), 2)

        rewritten = _parameterize(source, features)
        initial = _execute(source)
        first_pid = next(iter(features[0].profile_ids.values()))
        second_pid = next(iter(features[1].profile_ids.values()))
        self.assertNotEqual(first_pid, second_pid)

        neutral = {f"cadio_aspect_{pid}": 0.0 for pid in profile_ids}
        first_params = dict(neutral)
        first_params[f"cadio_aspect_{first_pid}"] = 0.12
        second_params = dict(neutral)
        second_params[f"cadio_aspect_{second_pid}"] = -0.12
        first_only = _execute(rewritten, first_params)
        second_only = _execute(rewritten, second_params)
        for changed in (first_only, second_only):
            self.assertTrue(changed.isValid())
            self.assertEqual(len(changed.Solids()), 1)
            self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)

        self.assertGreater(abs(first_only.Area()-initial.Area()), 1e-5)
        self.assertGreater(abs(second_only.Area()-initial.Area()), 1e-5)

    def test_multiple_helper_cut_sites_have_independent_parameters(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
def make_tool(radius, x):
    return cq.Workplane("XY").center(x, 0).circle(radius).extrude(61, both=True)
def apply_cuts(part):
    part = part.cut(make_tool(5, -20))
    part = part.cut(make_tool(7, 20))
    return part
result = apply_cuts(base)
"""
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        features = extract_cut_features(source)
        self.assertEqual(len(features), 2)
        ids = [next(iter(feature.profile_ids.values())) for feature in features]
        self.assertEqual(len(set(ids)), 2)

        rewritten = _parameterize(source, features)
        self.assertEqual(rewritten.count("cadio_affine_cut_tool((make_tool("), 2)
        initial = _execute(source)
        neutral = {f"cadio_aspect_{pid}": 0.0 for pid in ids}
        first_params = dict(neutral)
        first_params[f"cadio_aspect_{ids[0]}"] = 0.15
        second_params = dict(neutral)
        second_params[f"cadio_aspect_{ids[1]}"] = -0.15
        first_only = _execute(rewritten, first_params)
        second_only = _execute(rewritten, second_params)

        for changed in (first_only, second_only):
            self.assertTrue(changed.isValid())
            self.assertEqual(len(changed.Solids()), 1)
            self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)

        self.assertGreater(abs(first_only.Area()-initial.Area()), 1e-5)
        self.assertGreater(abs(second_only.Area()-initial.Area()), 1e-5)

    def test_helper_tool_position_and_shape_optimization_compose_once(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
def make_tool(radius, x):
    return cq.Workplane("XY").center(x, 0).circle(radius).extrude(61, both=True)
tool = make_tool(6, -20)
result = base.cut(tool)
"""
        features = extract_cut_features(source)
        self.assertEqual(len(features), 1)
        pid = next(iter(features[0].profile_ids.values()))

        rewritten = _parameterize(source, features, optimize_positions=True)
        self.assertEqual(rewritten.count("cadio_translate_tool(("), 1)

        initial = _execute(source)
        params = {
            f"cadio_aspect_{pid}": 0.12,
            "cadio_shift_u_0": 1.5,
            "cadio_shift_v_0": -0.5,
        }
        changed = _execute(rewritten, params)
        self.assertTrue(changed.isValid())
        self.assertEqual(len(changed.Solids()), 1)
        self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)

    def test_boolean_composed_cutters_are_parameterized_as_whole_tools(self):
        cases = {
            "Workplane.union": """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 20)
left = cq.Workplane("XY").center(-8, 0).circle(8).extrude(21, both=True)
right = cq.Workplane("XY").center(8, 0).circle(8).extrude(21, both=True)
tool = left.union(right)
result = base.cut(tool)
""",
            "Workplane.intersect": """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 20)
left = cq.Workplane("XY").center(-4, 0).circle(8).extrude(21, both=True)
right = cq.Workplane("XY").center(4, 0).circle(8).extrude(21, both=True)
tool = left.intersect(right)
result = base.cut(tool)
""",
            "Shape.fuse": """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 20)
left = cq.Workplane("XY").center(-8, 0).circle(8).extrude(21, both=True)
right = cq.Workplane("XY").center(8, 0).circle(8).extrude(21, both=True)
tool = left.val().fuse(right.val())
result = base.cut(tool)
""",
            "Shape.intersect": """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 20)
left = cq.Workplane("XY").center(-4, 0).circle(8).extrude(21, both=True)
right = cq.Workplane("XY").center(4, 0).circle(8).extrude(21, both=True)
tool = left.val().intersect(right.val())
result = base.cut(tool)
""",
        }

        for name, source in cases.items():
            with self.subTest(operation=name):
                analysis = inspect_cut_features(source)
                self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
                features = extract_cut_features(source)
                self.assertEqual(len(features), 1)
                feature = features[0]
                self.assertTrue(feature.boolean_tool)
                ids = {pid for pid in feature.profile_ids.values()}
                self.assertEqual(len(ids), 1)

                rewritten = _parameterize(source, features)
                self.assertIn("cadio_affine_cut_tool((", rewritten)
                initial = _execute(source)
                pid = next(iter(ids))
                changed = _execute(rewritten, {f"cadio_aspect_{pid}": 0.10})

                self.assertTrue(changed.isValid())
                self.assertEqual(len(changed.Solids()), len(initial.Solids()))
                volume_error = abs(changed.Volume() - initial.Volume()) / initial.Volume()
                self.assertLess(volume_error, 5e-4)

    def test_loop_cut_with_dynamic_radius_and_coordinates(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
base_radius = 4
result = base
for index, x in enumerate((-25, 0, 25)):
    radius = base_radius + index
    tool = cq.Workplane("XY").center(x, 0).circle(radius).extrude(61, both=True)
    result = result.cut(tool)
"""
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        features = extract_cut_features(source)
        self.assertEqual(len(features), 1)
        self.assertEqual(features[0].profile_types, ["circle"])

        rewritten = _parameterize(source, features)
        initial = _execute(source)
        params = {
            f"cadio_aspect_{pid}": 0.1
            for feature in features
            for pid in feature.profile_ids.values()
        }
        changed = _execute(rewritten, params)
        self.assertTrue(changed.isValid())
        self.assertEqual(len(changed.Solids()), 1)
        self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)

    def test_repeated_cut_inside_loop_preserves_all_instances(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
result = base
for x in (-25, 0, 25):
    tool = cq.Workplane("XY").center(x, 0).circle(5).extrude(61, both=True)
    result = result.cut(tool)
"""
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        features = extract_cut_features(source)
        self.assertEqual(len(features), 1)
        self.assertEqual(features[0].profile_types, ["circle"])

        rewritten = _parameterize(source, features)
        initial = _execute(source)
        params = {
            f"cadio_aspect_{pid}": 0.1
            for feature in features
            for pid in feature.profile_ids.values()
        }
        changed = _execute(rewritten, params)
        self.assertTrue(changed.isValid())
        self.assertEqual(len(changed.Solids()), 1)
        self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)

    def test_tool_returned_from_helper_function_is_resolved(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 60)
def make_tool(radius):
    profile = cq.Workplane("XY").circle(radius)
    return profile.extrude(61, both=True)
tool = make_tool(8)
result = base.cut(tool)
"""
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        features = extract_cut_features(source)
        self.assertEqual(len(features), 1)
        self.assertEqual(features[0].profile_types, ["circle"])

        rewritten = _parameterize(source, features)
        initial = _execute(source)
        params = {
            f"cadio_aspect_{pid}": 0.1
            for feature in features
            for pid in feature.profile_ids.values()
        }
        changed = _execute(rewritten, params)
        self.assertTrue(changed.isValid())
        self.assertEqual(len(changed.Solids()), 1)
        self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)

    def test_cutblind_and_cutthruall(self):
        for op in ("cutBlind(-60)", "cutThruAll()"):
            source = f'''import cadquery as cq
base=cq.Workplane("XY").box(100,80,60)
wp=base.faces(">Z").workplane().circle(10)
result=wp.{op}
'''
            with self.subTest(op=op):
                analysis = inspect_cut_features(source)
                self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
                features = extract_cut_features(source)
                code = _parameterize(source, features)
                original = _execute(source)
                changed = _execute(code, {f"cadio_aspect_{pid}": 0.1 for f in features for pid in f.profile_ids.values()})
                self.assertTrue(changed.isValid())
                self.assertLess(abs(changed.Volume()/original.Volume()-1), 5e-4)

    def test_cut_tool_translation_wrapper_for_profile_and_affine_fallback(self):
        samples = {
            "circle": BASE.format(tool=PROFILE_TOOLS["circle"]),
            "arc": BASE.format(tool=PROFILE_TOOLS["arc"]),
        }
        for kind, source in samples.items():
            with self.subTest(kind=kind):
                features = extract_cut_features(source)
                code = _parameterize(source, features, optimize_positions=True)
                params = {f"cadio_aspect_{pid}": 0.05 for feature in features for pid in feature.profile_ids.values()}
                params.update({f"cadio_shift_u_{feature.index}": 0.0 for feature in features})
                params.update({f"cadio_shift_v_{feature.index}": 0.0 for feature in features})
                result = _execute(code, params)
                self.assertTrue(result.isValid())
                self.assertEqual(len(result.Solids()), 1)

    def test_direct_hole_counterbore_countersink(self):
        drills = {
            "hole": ".hole(16, 60)",
            "cboreHole": ".cboreHole(16, 24, 5, 60)",
            "cskHole": ".cskHole(16, 24, 90, 60)",
        }
        for kind, call in drills.items():
            source = f'''import cadquery as cq
base=cq.Workplane("XY").box(100,80,60)
wp=base.faces(">Z").workplane()
result=wp{call}
'''
            with self.subTest(kind=kind):
                analysis = inspect_cut_features(source)
                self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
                features = extract_cut_features(source)
                rewritten = _parameterize(source, features)
                initial = _execute(source)
                changed = _execute(rewritten, {f"cadio_aspect_{pid}": 0.1 for f in features for pid in f.profile_ids.values()})
                self.assertTrue(changed.isValid())
                self.assertEqual(len(changed.Solids()), 1)
                self.assertLess(abs(changed.Volume()/initial.Volume()-1), 5e-4)



class SizeParameterizationTests(unittest.TestCase):
    """Regression tests for isotropic profile-size optimization."""

    def _assert_size_scale(self, source, expected_kind):
        features = extract_cut_features(source)
        self.assertEqual(len(features), 1)
        self.assertIn(expected_kind, features[0].profile_types)

        profile_ids = set(features[0].profile_ids.values())
        self.assertEqual(len(profile_ids), 1)
        pid = next(iter(profile_ids))

        rewritten = _parameterize(
            source, features, optimize_sizes=True
        )

        original = _execute(source)
        scale = 1.2

        scaled = _execute(rewritten, {
            f"cadio_size_{pid}": math.log(scale),
            f"cadio_aspect_{pid}": 0.0,
        })

        self.assertTrue(original.isValid())
        self.assertTrue(scaled.isValid())
        self.assertEqual(len(scaled.Solids()), 1)

        base_volume = 100.0 * 80.0 * 60.0
        removed_before = base_volume - original.Volume()
        removed_after = base_volume - scaled.Volume()

        self.assertGreater(removed_before, 0.0)
        self.assertAlmostEqual(
            removed_after / removed_before,
            scale ** 2,
            places=2,
        )

    def test_circle_radius_size_scale(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 60)
tool = cq.Workplane("XY").circle(8).extrude(61, both=True)
result = base.cut(tool)
"""
        self._assert_size_scale(source, "circle")

    def test_ellipse_both_radii_size_scale(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 60)
tool = cq.Workplane("XY").ellipse(12, 6).extrude(61, both=True)
result = base.cut(tool)
"""
        self._assert_size_scale(source, "ellipse")

    def test_rectangle_both_dimensions_size_scale(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 60)
tool = cq.Workplane("XY").rect(20, 10).extrude(61, both=True)
result = base.cut(tool)
"""
        self._assert_size_scale(source, "rect")

    def test_slot_length_and_width_size_scale(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 60)
tool = cq.Workplane("XY").slot2D(24, 8, 0).extrude(61, both=True)
result = base.cut(tool)
"""
        self._assert_size_scale(source, "slot2D")

    def test_direct_hole_diameter_size_scale(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 60)
wp = base.faces(">Z").workplane()
result = wp.hole(16, 60)
"""
        self._assert_size_scale(source, "hole")


class GeometryPerformanceRegressionTests(unittest.TestCase):
    def test_wire_distance_returns_conservative_circle_clearance(self):
        wire_a = cq.Workplane("XY").circle(5).wires().val()
        wire_b = cq.Workplane("XY").center(17, 0).circle(5).wires().val()

        distance = _wire_distance(wire_a, wire_b)

        # The exact gap is 7 mm. Curve sampling subtracts its conservative
        # deflection allowance, so the estimate may be slightly smaller.
        self.assertGreaterEqual(distance, 6.8)
        self.assertLessEqual(distance, 7.0 + 1e-8)

    def test_large_contours_use_spatial_pruning_and_keep_clearance_bound(self):
        def polygon_wire(radius, count, center_x=0.0):
            points = [
                (center_x + radius * math.cos(2.0 * math.pi * index / count),
                 radius * math.sin(2.0 * math.pi * index / count))
                for index in range(count)
            ]
            return cq.Workplane("XY").polyline(points).close().wires().val()

        wire_a = polygon_wire(10.0, 360, 0.0)
        wire_b = polygon_wire(10.0, 360, 25.0)
        distance = _wire_distance(wire_a, wire_b)

        # 360 x 360 segment pairs exceed the adaptive KD-tree threshold.
        # The true gap is 5 mm; preserve the 2 * 0.02 mm conservative margin.
        self.assertAlmostEqual(distance, 4.96, delta=0.02)

    def test_clearance_distance_is_skipped_at_objective_only_stations(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 40)
tool_a = cq.Workplane("XY").center(-15, 0).circle(8).extrude(41, both=True)
tool_b = cq.Workplane("XY").center(15, 0).circle(8).extrude(41, both=True)
result = base.cut(tool_a).cut(tool_b)
"""
        shape = _execute(source)
        from unittest.mock import patch

        with patch("cadio.universal._wire_distance", wraps=_wire_distance) as distance:
            inertia, records, clearance = _section_measure(
                shape, "Z", "X", stations=3, clearance_stations=5
            )

        self.assertTrue(math.isfinite(inertia))
        self.assertEqual(len(records), 3)
        self.assertIsNotNone(clearance)
        # Five clearance stations, three contour pairs (two hole-to-parent
        # and one sibling-hole pair) at each station. Objective-only stations
        # must not trigger the expensive contour-distance phase.
        self.assertEqual(distance.call_count, 15)

    def test_optimizer_reports_live_candidate_progress(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 40)
tool = cq.Workplane("XY").circle(8).extrude(41, both=True)
result = base.cut(tool)
"""
        events = []
        with tempfile.TemporaryDirectory() as tmp:
            report = optimize_cut_features(
                source, tmp, bending_axis="X", section_axis="Z",
                min_wall_mm=2.0, steps=2, restarts=1,
                max_aspect_ratio=1.2, objective_stations=3,
                clearance_stations=3, seed=7,
                progress_callback=events.append,
            )

        phases = [event.get("phase") for event in events]
        self.assertIn("baseline_started", phases)
        self.assertIn("search_started", phases)
        self.assertIn("candidate_started", phases)
        self.assertIn("candidate", phases)
        self.assertIn("completed", phases)
        self.assertGreater(report["optimizer"]["function_evaluations"], 0)


class PromptAndCompatibilityTests(unittest.TestCase):
    def test_prompt_maps_axis_and_wall(self):
        task = interpret_universal_prompt(
            "Максимизировать центральный момент инерции относительно оси Y. "
            "Сохранить объём и внешние габариты. Минимальная толщина стенки 3 мм.", "X")
        self.assertTrue(task["supported"], task["unsupported_requirements"])
        self.assertEqual(task["bending_axis"], "Y")
        self.assertEqual(task["min_wall_mm"], 3.0)

    def test_prompt_refuses_unimplemented_fea(self):
        task = interpret_universal_prompt("Снизить напряжения и максимальный прогиб при нагрузке 2 кН.")
        self.assertFalse(task["supported"])
        self.assertTrue(task["unsupported_requirements"])

    def test_prompt_refuses_outer_size_change(self):
        task = interpret_universal_prompt("Увеличить внешнюю ширину и длину детали, сохранив материал.")
        self.assertFalse(task["supported"])

    def test_row32_alias_chain_is_detected_without_adapter(self):
        analysis = inspect_cut_features(CADEVOLVE_ROW32)
        self.assertTrue(analysis["optimization_supported"], analysis.get("reason"))
        self.assertEqual(analysis["planes"], ["YZ"])
        self.assertIn("circle", analysis["profile_types"])
        self.assertEqual(analysis["independent_profile_parameter_count"], 1)
        self.assertIn("wp6", analysis["cut_features"][0]["variable_chain"])

    def test_multi_plane_requires_explicit_section_axis(self):
        source = '''import cadquery as cq
base=cq.Workplane("XY").box(100,80,60)
t1=cq.Workplane("XY").circle(5).extrude(61,both=True)
t2=cq.Workplane("YZ").circle(5).extrude(101,both=True)
result=base.cut(t1).cut(t2)
'''
        analysis = inspect_cut_features(source)
        self.assertTrue(analysis["requires_explicit_section_axis"])
        # Static profile rewriting is possible, but a common section objective
        # cannot be inferred until the user chooses the section axis.
        self.assertTrue(analysis["optimization_supported"])
        with self.assertRaisesRegex(ValueError, "разных плоскостях"):
            optimize_cut_features(source, "/tmp/cadio-multi-plane-test", bending_axis="Y", steps=2)


class RealOptimizationTests(unittest.TestCase):
    def test_multiple_mixed_profiles_are_optimized_independently(self):
        source = '''import cadquery as cq
base=cq.Workplane("XY").box(140,100,80)
t1=cq.Workplane("XY").center(-35,0).circle(10).extrude(81,both=True)
t2=cq.Workplane("XY").center(0,0).rect(18,12).extrude(81,both=True)
t3=cq.Workplane("XY").center(35,0).slot2D(25,8,90).extrude(81,both=True)
result=base.cut(t1).cut(t2).cut(t3)
'''
        with tempfile.TemporaryDirectory() as tmp:
            report = optimize_cut_features(source, tmp, bending_axis="X", section_axis="Z",
                                           min_wall_mm=2.0, steps=5, max_aspect_ratio=1.5,
                                           objective_stations=3, seed=7)
        self.assertTrue(report["valid_brep"])
        self.assertTrue(report["minimum_clearance_satisfied"])
        self.assertEqual(report["optimizer"]["independent_profile_parameters"], 3)
        self.assertLess(abs(report["volume_change_percent"]), 0.05)

    def test_overlapping_sequential_cut_tools_preserve_volume(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
tool = cq.Workplane("XY").center(-5, 0).circle(10).extrude(61, both=True)
result = base.cut(tool)
tool = cq.Workplane("XY").center(5, 0).circle(10).extrude(61, both=True)
result = result.cut(tool)
"""
        with tempfile.TemporaryDirectory() as tmp:
            report = optimize_cut_features(
                source, tmp, bending_axis="X", section_axis="Z",
                min_wall_mm=0.0, steps=3, max_aspect_ratio=1.2,
                objective_stations=3, seed=42, restarts=1,
                volume_tolerance=5e-4,
            )
        self.assertTrue(report["valid_brep"])
        self.assertEqual(report["solid_count"], 1)
        self.assertLessEqual(abs(report["volume_change_percent"]), 0.05 + 1e-8)
        self.assertEqual(report["optimizer"]["cut_operations"], 2)
        self.assertEqual(report["optimizer"]["independent_profile_parameters"], 2)

    def test_real_boolean_composed_cutters_optimize_and_preserve_volume(self):
        cases = {
            "union": """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 20)
left = cq.Workplane("XY").center(-6, 0).circle(8).extrude(21, both=True)
right = cq.Workplane("XY").center(6, 0).circle(8).extrude(21, both=True)
tool = left.union(right)
result = base.cut(tool)
""",
            "intersect": """import cadquery as cq
base = cq.Workplane("XY").box(100, 80, 20)
left = cq.Workplane("XY").center(-4, 0).circle(8).extrude(21, both=True)
right = cq.Workplane("XY").center(4, 0).circle(8).extrude(21, both=True)
tool = left.intersect(right)
result = base.cut(tool)
""",
        }

        for operation, source in cases.items():
            with self.subTest(operation=operation):
                with tempfile.TemporaryDirectory() as tmp:
                    report = optimize_cut_features(
                        source, tmp,
                        bending_axis="X",
                        section_axis="Z",
                        min_wall_mm=0.0,
                        steps=3,
                        max_aspect_ratio=1.1,
                        objective_stations=3,
                        seed=42,
                        restarts=1,
                        volume_tolerance=5e-4,
                    )

                self.assertTrue(report["valid_brep"])
                self.assertEqual(report["solid_count"], 1)
                self.assertEqual(report["optimizer"]["independent_profile_parameters"], 1)
                self.assertLessEqual(abs(report["volume_change_percent"]), 0.05 + 1e-8)

    def test_boolean_operations_in_base_preserve_optimized_geometry(self):
        cases = {
            "Base union": """import cadquery as cq
a = cq.Workplane("XY").box(40, 30, 20)
b = cq.Workplane("XY").center(15, 0).box(40, 30, 20)
base = a.union(b)
tool = cq.Workplane("XY").center(-15, 0).circle(3).extrude(21, both=True)
result = base.cut(tool)
""",
            "Base intersection": """import cadquery as cq
a = cq.Workplane("XY").box(40, 30, 20)
b = cq.Workplane("XY").center(15, 0).box(40, 30, 20)
base = a.intersect(b)
tool = cq.Workplane("XY").circle(3).extrude(21, both=True)
result = base.cut(tool)
""",
        }

        for operation, source in cases.items():
            with self.subTest(operation=operation):
                with tempfile.TemporaryDirectory() as tmp:
                    report = optimize_cut_features(
                        source, tmp,
                        bending_axis="X",
                        section_axis="Z",
                        min_wall_mm=0.0,
                        steps=2,
                        max_aspect_ratio=1.1,
                        objective_stations=3,
                        seed=42,
                        restarts=1,
                    )

                self.assertTrue(report["valid_brep"])
                self.assertEqual(report["solid_count"], 1)
                self.assertLessEqual(abs(report["volume_change_percent"]), 0.05 + 1e-8)
                self.assertGreater(report["relative_improvement_percent"], 0.0)

    def test_xy_position_optimizer_uses_plane_specific_shift_limits(self):
        source = """import cadquery as cq
base = cq.Workplane("XY").box(120, 80, 60)
tool1 = cq.Workplane("XY").center(-20, 20).circle(5).extrude(61, both=True)
tool2 = cq.Workplane("XY").center(20, -20).circle(5).extrude(61, both=True)
result = base.cut(tool1).cut(tool2)
"""
        with tempfile.TemporaryDirectory() as tmp:
            report = optimize_cut_features(
                source, tmp,
                bending_axis="X", section_axis="Z",
                min_wall_mm=2.0, optimize_positions=True,
                steps=8, max_aspect_ratio=1.2,
                objective_stations=5, seed=42, restarts=2,
            )

        self.assertTrue(report["valid_brep"])
        self.assertEqual(report["solid_count"], 1)
        self.assertTrue(report["minimum_clearance_satisfied"])
        self.assertLess(abs(report["volume_change_percent"]), 0.05)
        positions = report["optimized"]["cut_tool_positions"]
        self.assertEqual(len(positions), 2)
        self.assertTrue(all(abs(row["shift_v_mm"]) > 7.2 for row in positions))
        self.assertTrue(all(row["plane"] == "XY" for row in positions))


    def test_real_direct_drilling_feature_optimizes(self):
        source = '''import cadquery as cq
base=cq.Workplane("XY").box(100,80,60)
wp=base.faces(">Z").workplane()
result=wp.cboreHole(16,24,5,60)
'''
        with tempfile.TemporaryDirectory() as tmp:
            report = optimize_cut_features(source, tmp, bending_axis="X", section_axis="Z",
                                           min_wall_mm=2.0, steps=5, max_aspect_ratio=1.5,
                                           objective_stations=3, seed=11)
        self.assertTrue(report["valid_brep"])
        self.assertEqual(report["solid_count"], 1)
        self.assertTrue(report["minimum_clearance_satisfied"])
        self.assertLess(abs(report["volume_change_percent"]), 0.05)

    def test_real_cadevolve_row32_optimizes_original_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = optimize_cut_features(
                CADEVOLVE_ROW32, tmp, bending_axis="Y", section_axis="X",
                min_wall_mm=2.0, steps=12, max_aspect_ratio=1.8,
                objective_stations=5, seed=42,
            )
        self.assertTrue(report["valid_brep"])
        self.assertEqual(report["solid_count"], 1)
        self.assertTrue(report["minimum_clearance_satisfied"])
        self.assertAlmostEqual(report["volume_change_percent"], 0.0, places=7)
        self.assertGreater(report["relative_improvement_percent"], 0.0)
        self.assertEqual(report["source_features"][0]["profile_types"], ["circle"])


class UniversalApiTests(unittest.TestCase):
    def test_universal_workspace_route_serves_page(self):
        from fastapi.testclient import TestClient
        from webapp.server import app
        response = TestClient(app).get("/cadio/universal")
        self.assertEqual(response.status_code, 200)
        self.assertIn("CADio 0.5.1", response.text)
        self.assertIn("universal.js", response.text)

    def test_universal_analyze_route_detects_row32(self):
        from fastapi.testclient import TestClient
        from webapp.server import app
        response = TestClient(app).post("/api/cadio/universal/analyze", json={
            "code": CADEVOLVE_ROW32,
            "prompt": "Максимизировать центральный момент инерции относительно оси Y. Сохранить объём и внешние габариты. Минимальная толщина стенки 2 мм.",
            "bending_axis": "Y", "section_axis": "X",
        })
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["optimization_supported"], data.get("limitations"))
        self.assertEqual(data["analysis"]["profile_types"], ["circle"])
        self.assertEqual(data["task"]["section_axis"], "X")

    def test_universal_optimization_requires_execution_confirmation(self):
        from fastapi.testclient import TestClient
        from webapp.server import app
        response = TestClient(app).post("/api/cadio/universal/optimize", json={
            "code": CADEVOLVE_ROW32,
            "prompt": "Максимизировать момент инерции относительно Y, сохранить объём и габариты.",
            "bending_axis": "Y", "section_axis": "X", "confirm_execution": False,
        })
        self.assertEqual(response.status_code, 400)

    def test_universal_dataset_audit_is_static_only(self):
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        from webapp.server import app
        with patch("webapp.server.get_dataset_rows", return_value={32: {
            "row": {"source_id": "src_test", "normalized_archive_member_path": "row32.py", "source_feature_tags": ["void_cut"]},
            "code": CADEVOLVE_ROW32,
        }}):
            response = TestClient(app).post("/api/cadio/universal/dataset-audit", json={"start_row": 32, "count": 1})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data["executed_python"])
        self.assertEqual(data["summary"]["static_candidates"], 1)

    def test_universal_optimization_runs_as_polled_job(self):
        import time
        from fastapi.testclient import TestClient
        from webapp.server import app
        source = '''import cadquery as cq
base=cq.Workplane("XY").box(100,80,60)
tool=cq.Workplane("XY").circle(10).extrude(61,both=True)
result=base.cut(tool)
'''
        client = TestClient(app)
        response = client.post("/api/cadio/universal/optimize", json={
            "code": source,
            "prompt": "Максимизировать момент инерции относительно X. Сохранить объём и внешние габариты. Минимальная толщина стенки 2 мм.",
            "bending_axis": "X", "section_axis": "Z", "confirm_execution": True,
            "steps": 3, "max_axis_scale": 1.2, "objective_stations": 3, "min_wall": 2.0,
        })
        self.assertEqual(response.status_code, 200, response.text)
        queued = response.json()
        self.assertEqual(queued["status"], "queued")
        deadline = time.monotonic() + 180.0
        while True:
            job_response = client.get(queued["poll_url"])
            self.assertEqual(job_response.status_code, 200)
            job = job_response.json()

            if job["status"] in {"success", "failed"}:
                break

            if time.monotonic() >= deadline:
                elapsed = time.monotonic() - deadline + 180.0
                self.fail(
                    f"CAD job did not finish within 180 seconds; "
                    f"status={job['status']!r}, "
                    f"progress={job.get('progress')!r}, "
                    f"elapsed={elapsed:.1f}s"
                )

            time.sleep(0.2)

        self.assertEqual(
            job["status"], "success",
            f"Job failed: error={job.get('error')!r}; "
            f"progress={job.get('progress')!r}"
        )
        self.assertTrue(job["result"]["report"]["valid_brep"])
        self.assertTrue(job["result"]["verification"]["minimum_wall_satisfied"])



class ConstructionGraphRegressionTests(unittest.TestCase):
    def test_same_line_cut_and_profile_calls_are_matched_by_ast_column(self):
        source = """import cadquery as cq
base = cq.Workplane('XY').box(80, 60, 40)
tool_a = cq.Workplane('XY').circle(4).extrude(41, both=True); tool_b = cq.Workplane('XY').circle(6).extrude(41, both=True)
result = base.cut(tool_a); result = result.cut(tool_b)
"""
        graph = build_construction_graph(source)
        cuts = sorted(
            (node for node in graph["nodes"] if node.get("kind") == "operation" and node.get("operation") == "cut"),
            key=lambda node: node["column"],
        )
        self.assertEqual(len(cuts), 2)
        self.assertEqual([node["cut_feature"]["index"] for node in cuts], [0, 1])
        profiles = [node for node in graph["nodes"] if node.get("recognized_profile")]
        self.assertEqual(len(profiles), 2)
        self.assertEqual({node["profile_id"] for node in profiles}, {0, 1})

    def test_nested_function_locals_do_not_shadow_module_assignments(self):
        source = """import cadquery as cq
radius = 8
def make_tool():
    radius = 20
    return cq.Workplane('XY').circle(radius).extrude(50, both=True)
tool = cq.Workplane('XY').circle(radius).extrude(50, both=True)
"""
        tree = ast.parse(source)
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef))
        circles = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "circle"]
        local_call = min(circles, key=lambda node: node.lineno)
        module_call = max(circles, key=lambda node: node.lineno)
        self.assertEqual(_numeric(local_call.args[0], _assignments(tree, before=local_call)), 20.0)
        self.assertEqual(_numeric(module_call.args[0], _assignments(tree, before=module_call)), 8.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
