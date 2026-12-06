import unittest

from cadio.validation import (
    MeshThicknessAnalyzer, SurfaceMesh, ThicknessOptions, ValidationStatus,
)


def box_shell_mesh(outer_half=10.0, inner_bounds=(-8.0, 8.0, -8.0, 8.0, -8.0, 8.0)):
    vertices = []
    lookup = {}
    triangles = []

    def vertex(point):
        key = tuple(float(v) for v in point)
        if key not in lookup:
            lookup[key] = len(vertices)
            vertices.append(key)
        return lookup[key]

    def add_box(bounds, reverse=False):
        xmin, xmax, ymin, ymax, zmin, zmax = bounds
        points = [
            (xmin, ymin, zmin), (xmax, ymin, zmin),
            (xmax, ymax, zmin), (xmin, ymax, zmin),
            (xmin, ymin, zmax), (xmax, ymin, zmax),
            (xmax, ymax, zmax), (xmin, ymax, zmax),
        ]
        faces = [
            (0, 3, 2, 1),  # -Z
            (4, 5, 6, 7),  # +Z
            (0, 1, 5, 4),  # -Y
            (3, 7, 6, 2),  # +Y
            (0, 4, 7, 3),  # -X
            (1, 2, 6, 5),  # +X
        ]
        for face in faces:
            ids = [vertex(points[i]) for i in face]
            if reverse:
                ids.reverse()
            triangles.append((ids[0], ids[1], ids[2]))
            triangles.append((ids[0], ids[2], ids[3]))

    outer = (-outer_half, outer_half, -outer_half, outer_half, -outer_half, outer_half)
    add_box(outer, reverse=False)
    add_box(inner_bounds, reverse=True)
    return SurfaceMesh(vertices, triangles)


class MeshThicknessTests(unittest.TestCase):
    def test_analytical_hollow_box_detects_two_mm_wall(self):
        mesh = box_shell_mesh(10.0, (-8.0, 8.0, -8.0, 8.0, -8.0, 8.0))
        report = MeshThicknessAnalyzer(ThicknessOptions(
            max_samples=1000, mesh_deflection_mm=0.01,
            ray_start_offset_mm=0.001, minimum_wall_mm=1.5,
        )).analyze(mesh)
        self.assertAlmostEqual(report.minimum_sampled_mm, 2.0, places=5)
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.critical_sample_count, 0)
        self.assertEqual(report.certification, "not_certified")

    def test_analytical_thin_wall_is_failed_not_false_safe(self):
        # The +X wall is only 0.5 mm; all other walls are 1 mm.
        mesh = box_shell_mesh(10.0, (-9.0, 9.5, -9.0, 9.0, -9.0, 9.0))
        report = MeshThicknessAnalyzer(ThicknessOptions(
            max_samples=1000, mesh_deflection_mm=0.01,
            ray_start_offset_mm=0.001, minimum_wall_mm=0.8,
        )).analyze(mesh)
        self.assertIsNotNone(report.minimum_sampled_mm)
        self.assertLess(report.minimum_sampled_mm, 0.8)
        self.assertEqual(report.status, ValidationStatus.FAILED)
        self.assertGreater(report.critical_sample_count, 0)

    def test_open_mesh_is_inconclusive(self):
        closed = box_shell_mesh()
        # Remove one triangle to open the boundary.
        open_mesh = SurfaceMesh(closed.vertices, closed.triangles[:-1])
        report = MeshThicknessAnalyzer().analyze(open_mesh)
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)
        self.assertEqual(report.ray_hit_count, 0)
        self.assertTrue(any("open or non-manifold" in item for item in report.warnings))

    def test_sampling_cap_is_reported(self):
        mesh = box_shell_mesh()
        report = MeshThicknessAnalyzer(ThicknessOptions(max_samples=4)).analyze(mesh)
        self.assertEqual(report.sample_count, 4)
        self.assertLess(report.sample_coverage, 1.0)
        self.assertEqual(report.status, ValidationStatus.INCONCLUSIVE)


    def test_cadquery_tessellate_adapter_uses_explicit_mesh_controls(self):
        from types import SimpleNamespace
        from cadio.validation import analyze_cadquery_shape

        source_mesh = box_shell_mesh(10.0, (-8.0, 8.0, -8.0, 8.0, -8.0, 8.0))
        class FakeShape:
            def __init__(self):
                self.calls = []
            def isValid(self):
                return True
            def Solids(self):
                return [self]
            def tessellate(self, tolerance, angular_tolerance):
                self.calls.append((tolerance, angular_tolerance))
                vertices = [SimpleNamespace(x=x, y=y, z=z) for x, y, z in source_mesh.vertices]
                return vertices, source_mesh.triangles

        fake = FakeShape()
        report = analyze_cadquery_shape(
            fake,
            options=ThicknessOptions(
                mesh_deflection_mm=0.025, angular_tolerance_rad=0.08,
                ray_start_offset_mm=0.001,
            ),
        )
        self.assertEqual(fake.calls, [(0.025, 0.08)])
        self.assertAlmostEqual(report.minimum_sampled_mm, 2.0, places=5)

    def test_invalid_option_is_rejected(self):
        with self.assertRaises(ValueError):
            ThicknessOptions(max_samples=0)


if __name__ == "__main__":
    unittest.main()
