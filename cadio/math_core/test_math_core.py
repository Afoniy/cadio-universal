import unittest
from dataclasses import dataclass

from cadio.math_core.geometry_snapshot import GeometrySnapshot
from cadio.math_core.feature_registry import FeatureRegistry


class FakeBBox:
    xmin, xmax = 0.0, 10.0
    ymin, ymax = 0.0, 20.0
    zmin, zmax = 0.0, 30.0


class FakeShape:
    def __init__(self, *, valid=True, solids=1, shells=1, volume=100.0):
        self.valid = valid
        self.solids = solids
        self.shells = shells
        self.volume = volume

    def BoundingBox(self): return FakeBBox()
    def Volume(self): return self.volume
    def Solids(self): return [object()] * self.solids
    def Shells(self): return [object()] * self.shells
    def Faces(self): return [object()] * 6
    def Edges(self): return [object()] * 12
    def Vertices(self): return [object()] * 8
    def isValid(self): return self.valid


@dataclass
class FakeFeature:
    index: int
    operation: str = "cut"
    plane: str = "XY"
    section_axis: str = "Z"
    profile_types: tuple = ("circle",)
    line: int = 12
    variable_chain: tuple = ("hole",)
    parameter_kind: str = "diameter"
    boolean_tool: str = "single"
    profile_ids: tuple = ("p0",)


class GeometrySnapshotTests(unittest.TestCase):
    def test_01_capture_valid_shape(self):
        snap = GeometrySnapshot.capture(FakeShape())
        self.assertEqual(snap.volume_mm3, 100.0)
        self.assertEqual(snap.solid_count, 1)

    def test_02_rejects_invalid_shape(self):
        with self.assertRaises(ValueError):
            GeometrySnapshot.capture(FakeShape(valid=False))

    def test_03_rejects_empty_or_no_solids(self):
        with self.assertRaises(ValueError):
            GeometrySnapshot.capture(None)
        with self.assertRaises(ValueError):
            GeometrySnapshot.capture(FakeShape(solids=0))

    def test_04_bbox_tolerance(self):
        a = GeometrySnapshot.capture(FakeShape())
        b = GeometrySnapshot.capture(FakeShape())
        self.assertTrue(a.matches_outer_bounds(b, 0.0))
        self.assertEqual(a.max_bbox_delta(b), 0.0)

    def test_05_volume_relative_delta(self):
        a = GeometrySnapshot.capture(FakeShape(volume=100))
        b = GeometrySnapshot.capture(FakeShape(volume=105))
        self.assertAlmostEqual(a.volume_relative_delta(b), 0.05)

    def test_06_topology_compatibility(self):
        a = GeometrySnapshot.capture(FakeShape(solids=1, shells=1))
        b = GeometrySnapshot.capture(FakeShape(solids=1, shells=1))
        c = GeometrySnapshot.capture(FakeShape(solids=2, shells=2))
        self.assertTrue(a.topology_compatible(b))
        self.assertFalse(a.topology_compatible(c))

    def test_07_registry_converts_dataclass_and_mapping(self):
        registry = FeatureRegistry.from_features([
            FakeFeature(index=2),
            {"index": 1, "operation": "cutBlind", "plane": "XZ",
             "section_axis": "Y", "profile_types": ["rectangle"]},
        ])
        self.assertEqual(registry.count, 2)
        self.assertEqual(registry.features[0].index, 1)
        self.assertEqual(registry.by_id(2).profile_ids, ("p0",))

    def test_07b_mapping_profile_ids_use_values(self):
        feature = FakeFeature(index=5, profile_ids={"ast-call-object": 17})
        registry = FeatureRegistry.from_features([feature])
        self.assertEqual(registry.by_id(5).profile_ids, (17,))

    def test_08_rejects_duplicate_ids(self):
        with self.assertRaises(ValueError):
            FeatureRegistry.from_features([
                FakeFeature(index=1), FakeFeature(index=1)
            ])

    def test_09_rejects_invalid_plane_and_axis(self):
        with self.assertRaises(ValueError):
            FeatureRegistry.from_features([
                {"index": 0, "plane": "AB"}
            ])
        with self.assertRaises(ValueError):
            FeatureRegistry.from_features([
                {"index": 0, "plane": "XY", "section_axis": "Q"}
            ])

    def test_10_filters_by_plane(self):
        registry = FeatureRegistry.from_features([
            {"index": 0, "plane": "XY"},
            {"index": 1, "plane": "XZ"},
            {"index": 2, "plane": "XY"},
        ])
        self.assertEqual(
            [x.index for x in registry.by_plane("XY")], [0, 2]
        )

    def test_11_public_serialization(self):
        registry = FeatureRegistry.from_features([FakeFeature(index=4)])
        data = registry.public()
        self.assertEqual(data[0]["index"], 4)
        self.assertEqual(data[0]["profile_types"], ["circle"])
        self.assertEqual(data[0]["profile_ids"], ["p0"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
