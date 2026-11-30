# CADio Next-Generation Foundation — hardening increment 2

This increment adds validated optimization contracts and a first executable
bridge from the existing CADio Universal cut-feature recognizer into the
NextGen optimizer. Existing `cadio/universal.py`, `cadio/task.py`, API routes
and the current web interface are not overwritten.

## What is included

- `cadio.nextgen.task_spec`: validated task, objective, variable and constraint
  schemas. Objective metrics can represent multiple stations, with real
  `minimum`, `mean`, `maximum`, `single` and `weighted_mean` aggregation.
- `cadio.nextgen.problem`: constrained optimizer for continuous and mixed
  variables. It validates measurements, rejects missing/non-finite metrics,
  decodes integer/binary variables before caching, and returns the best
  feasible candidate seen (including the original baseline), not simply the
  optimizer's last iterate.
- `cadio.objectives.section_inertia`: exact polygon-loop area, centroid,
  centroidal Ix/Iy/Ixy and principal moments. It rejects degenerate,
  self-intersecting, crossing or touching contours and checks the required
  orientation/nesting parity. Outer contours and islands are counter-clockwise;
  holes are clockwise.
- `cadio.features.registry`: family-adapter contract and central checks for
  feature IDs, recognition confidence, duplicate variables and variable bounds.
- `cadio.features.universal_cut`: an adapter that reuses the established
  AST-only `extract_cut_features` and `_parameterize` functions. It maps cut
  profiles to aspect/size/position variables, verifies source-revision hashes,
  and supports applying multiple cut-feature variables in one source rewrite.
- `cadio.nextgen.cadquery_evaluator`: rebuilds candidate CadQuery B-Reps through
  the existing trusted-code execution path, captures geometry snapshots,
  enforces solid/volume/bounding-box contracts, and reports sampled section
  inertia and sampled clearance to `OptimizationProblem`.
- `design_variables_for_features`: collects adapter variables and rejects
  inconsistent duplicate definitions.
- `tests/test_nextgen_foundation.py`: 46 tests for schema, optimizer,
  polygon section properties, adapter, multi-feature rewrite and evaluator
  contracts. The suite includes a real CadQuery/OpenCascade B-Rep optimization
  test. In the portable package-build environment, one additional test that
  calls the actual repository `cadio.universal` parser/parameterizer is skipped
  because that legacy file is not bundled here; it will run automatically in
  the user's full CADio checkout.

## Minimal integration example

The adapter only recognizes features that the current Universal AST recognizer
already supports. The example below assumes `source` is trusted CadQuery code.

```python
from cadio.features.universal_cut import UniversalCutFeatureAdapter
from cadio.nextgen import (
    TaskSpec, ObjectiveSpec, ConstraintSpec,
    OptimizationProblem, CadQuerySectionEvaluator,
    design_variables_for_features,
)

source = open("model.py", encoding="utf-8").read()
adapter = UniversalCutFeatureAdapter()
features = adapter.discover(source)

variables = design_variables_for_features(adapter, features)
task = TaskSpec(
    objective=ObjectiveSpec(
        metric="min_section_inertia_mm4",
        axis="Y",
        section_axis="Z",
        aggregation="minimum",
    ),
    variables=variables,
    constraints=(
        ConstraintSpec(
            name="minimum_wall",
            metric="min_sampled_clearance_mm",
            relation=">=",
            value=2.0,
            unit="mm",
        ),
    ),
)

evaluator = CadQuerySectionEvaluator(source, features, adapter, task)
problem = OptimizationProblem(task, evaluator)
result = problem.solve(method="SLSQP", max_iterations=120)
if not result.feasible:
    raise RuntimeError(result.message)
best_shape = evaluator.build_shape(result.design)
```

For several cuts, `design_variables_for_features` gathers all independent
variables and `CadQuerySectionEvaluator` applies the whole design in one pass.
The supported objective metric names include `area_moment_of_inertia`,
`section_inertia_mm4`, `mean_section_inertia_mm4`,
`min_section_inertia_mm4`, `max_section_inertia_mm4`, `IX/IY/IZ` (for the
selected bending axis), and station names such as `station_1_IY_mm4` or
`station_1_area_mm2`. `ObjectiveSpec.metrics` can list station names for
minimum/mean/maximum aggregation; `weighted_mean` uses its weight keys.

## Engineering boundaries — do not overclaim

1. Feature discovery is static Python AST recognition, not reconstruction of
   a complete OpenCascade feature-history tree. `recognition_confidence=1.0`
   means the AST pattern matched; it does not mean the geometry was verified.
2. The CAD evaluator executes the supplied Python source to rebuild geometry.
   This is not a security sandbox. Run only trusted source code.
3. Wall clearance remains sampled across selected cross-sections. It is not a
   proof of global 3D minimum wall thickness.
4. The inertia objective is geometric. It does not evaluate real loads,
   stresses, deflection, buckling, fatigue, contact or safety factor. This is
   not FEA and must not be presented as an FEA result.
5. The adapter exposes currently recognized cut-profile variables only. It
   does not yet create/delete holes, generate ribs, edit arbitrary features,
   or perform topology optimization.
6. The bridge and evaluator are a new opt-in NextGen path. The current
   `cadio.universal.optimize_cut_features` and web UI remain unchanged. The
   production-pipeline integration test is included and will run in the full
   checkout, but it must pass there before the new path is enabled in the UI.
7. Polygon-loop inertia is exact for straight-edged polygons. Curved CAD
   sections should use the existing B-Rep integration path or a separately
   validated curved-boundary method; do not silently polygonize them and call
   the result exact.

## Install in the existing Windows checkout

Extract the archive to a temporary directory, then run the installer from the
CADio project root. The installer checks that `cadio/universal.py` and
`webapp/server.py` exist before writing anything, validates the complete
payload, and backs up each destination file before replacing it. The installer
is saved as UTF-8 with BOM for Windows PowerShell 5.1 compatibility. It does
not change the existing Universal engine.

Run the new suite, then the existing fast regressions:

```powershell
python -m py_compile cadio/nextgen/*.py cadio/objectives/*.py cadio/features/*.py
python -m unittest -v tests.test_nextgen_foundation
python -m unittest -v cadio_test_suite.py cadlab_test_suite.py
```

Do not commit generated STEP/STL files, `_nextgen_package`, Python caches or
backup files. Do not push this increment until the real local test output has
been reviewed.
