# CADio Universal — performance improvements

This document describes performance and usability improvements integrated
directly into the CADio Universal source code.

## Geometry clearance

- Adaptive wire-to-wire distance calculation.
- Exact segment-distance evaluation for candidate pairs.
- Spatial pruning with scipy.spatial.cKDTree for large contours.
- Conservative clearance correction for curve discretization.
- Clearance distance calculations are skipped at objective-only stations.
- Dedicated clearance checks remain active at clearance stations.

## Optimization progress

- Live progress callbacks from the optimizer.
- Progress phases include baseline validation, parameter search,
  candidate evaluation, final validation, and export.
- Job status includes evaluation counters and progress details.
- The web interface displays elapsed optimization time.

## Export pipeline

- Reuses STL files exported from the validated B-Rep geometry.
- Avoids executing best.py a second time for unused UI face-picking metadata.

## Volume preservation

- Default volume-change tolerance is 0%.
- The optimizer preserves volume within its internal numerical tolerance.
- Surface area is not constrained to remain constant.

## Regression tests

The Universal test suite covers profile recognition, geometry optimization,
clearance calculations, volume preservation, API behavior, and progress
reporting.
