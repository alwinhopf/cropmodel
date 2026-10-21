# Selecting cells at a study boundary

R and Python expose the same two modes through `grid_boundary_selection`:

| Mode | Inclusion rule | Default |
|---|---|---|
| `centre_inside` | Retain centres inside or on the study boundary | Yes; preserves existing point placement and IDs |
| `cell_intersection` | Retain centres whose square cell has positive-area overlap with the boundary | Opt in |

A boundary touch along only a line or point is excluded in intersection mode.
Holes and disconnected polygons are respected. A centre can be outside the
study area, including over water, while its cell contains eligible land.
Cropland eligibility and provider availability are subsequent checks; a
geometrically complete grid does not guarantee successful model input coverage.

## Inclusion, clipping and sampling are separate choices

Cell inclusion decides which cells exist. `cropland_clip_to_boundary` decides
whether cropland area is counted within the boundary or within full squares.
`sampling_strategy` decides where to extract soil and weather within retained
cells. Selecting intersection mode alone neither relocates a centre nor clips
the exported point layer. Use `build_sampling_grid` for explicit cell and
sample-support polygons and an area audit. Use an equal-area, metre-based CRS
for area-weighted production, and the same CRS for generating cell anchors and
building their footprints. The sampling API rejects a CRS mismatch for
intersection grids. Clipping is needed for domain production totals.

For example, a previous 300 km study retained 25 centre-inside cells. Including
boundary-intersecting cells produced 41 geometric cells, of which 39 contained
eligible cropland. These counts depend on the domain, lattice origin and mask;
they are not properties of 300 km resolution alone. Counts and regional totals
from the two footprints must not be compared without common-support analysis.

## Workflow configuration

Both owned drivers under `workflows/gridded/` accept:

```yaml
grid_boundary_selection: cell_intersection  # centre_inside restores legacy mode
use_master_grid: true
master_grid_spacing_meters: 1000
master_grid_crs: EPSG:5070
master_grid_origin_x: 0
master_grid_origin_y: 0
master_grid_phase_row: 0
master_grid_phase_col: 0
master_grid_coverage_spacing_m: 300000
grid_spacing_meters: 300000
cropland_clip_to_boundary: true
```

`master_grid_coverage_spacing_m` is the largest target cell width that the
master must support. `null` uses the current target width. Set the maximum
explicitly when deriving several resolutions. Width must be finite and at
least the master spacing and requested target width. Target spacing still
must be an integer multiple of master spacing. Intersection mode requires a
projected CRS in metres. In the owned workflow's legacy cropland extractor,
the cropland raster CRS must match `master_grid_crs`; reproject explicitly
before running. Intersection mode cannot infer square support for an arbitrary
existing-point shapefile, so that combination is rejected.

The new mode uses an origin-anchored lattice even when `use_master_grid` is
false. Centre-inside mode preserves the older independent-grid algorithm when
`use_master_grid` is false. Use a persistent master when comparing resolutions.

## Python API

```python
from cropmodel_runtime import create_master_grid_points, derive_nested_grid_points

master = create_master_grid_points(
    boundary, 1000, "master.gpkg", grid_crs="EPSG:5070",
    grid_boundary_selection="cell_intersection", coverage_spacing_m=300000,
)
coarse = derive_nested_grid_points(
    master, 300000, "coarse.gpkg", boundary_shape=boundary,
    grid_boundary_selection="cell_intersection",
)
```

`create_grid_points(boundary, spacing, path, grid_boundary_selection="cell_intersection",
grid_crs="EPSG:5070")` is also available for a single width.

## Native R API

```r
master <- create_master_grid_points(
  boundary, 1000, "master.gpkg", grid_crs="EPSG:5070",
  grid_boundary_selection="cell_intersection", coverage_spacing_m=300000)
coarse <- derive_nested_grid_points(
  master, 300000, "coarse.gpkg", boundary_shape=boundary,
  grid_boundary_selection="cell_intersection")
```

Keep the requested mode explicit when deriving. Intersection masters record
`BND_MODE`, `COVER_M`, and `GRID_CRS`; legacy masters lack those fields. Unsafe
reuse of a centre-filtered or under-padded master fails with a regeneration
message. Prefer GeoPackage for masters, especially for custom CRS definitions
whose WKT can exceed Shapefile text limits.

Row/column locations are nested and IDs remain attached to the same master
locations. Retained boundary-filtered point sets need not be strict subsets:
a coarse square may intersect the domain even when the smaller square at that
same centre does not. This is expected and does not change the lattice.

## Caches, provenance and migration

`grid_boundary_key(config, base)` returns the same content key in R and Python.
It includes the boundary mode, coverage width, spacing, CRS, origins/phases,
boundary filters and hashes of the boundary SHP/DBF/PRJ files. The owned drivers
append this key to grid, weather, soil, run and result identities for the new
mode; changing it cannot silently reuse legacy outputs. Default centre-inside
mode returns an empty key and keeps the existing naming scheme. Sampling-grid
identities also include the key only for the new mode, preserving default
identities. Exported masters carry their mode and maximum coverage width.

Raw provider archives may be shared where scientifically valid, but point
outputs require matching location and provenance. Old centre-filtered masters
cannot recover omitted edge centres by changing a flag: regenerate the master,
derived grids and affected point inputs/results in a separate output directory.
Explicit custom master paths are checked at derivation and rejected if unsafe.
The owned drivers also write a `.boundary-key` master sidecar and check it
before reuse, including boundary filters and source-file hashes. A custom master
without this workflow stamp requires `reuse_master_grid: false` to regenerate
it explicitly; changing the mode alone cannot relabel that file as compatible.
Full state coverage can increase sample counts, download effort and run time.

The owned monorepo workflow supports the setting. Older separately checked-out
tutorials or study drivers must forward these keys and call the new APIs before
they can support it; installing the library alone cannot update their orchestration.
The existing Bioenergy experiment helper remains frozen for its active rerun;
it already uses the equivalent covering-cell definition. Switch future runs
to this packaged option after validating the consumer integration.

## Tests

`tests/test_grid_boundary.py` covers default compatibility, slivers, holes,
islands, zero-area touches, several nested widths/phases, stable IDs, invalid
settings, unsafe master reuse and cache invalidation. Its native R execution
compares actual IDs, row/column coordinates and content keys. Native R tests
under `tests/testthat/test_master_grid.R` check area conservation and errors.
Workflow integration tests exercise settings and generated point/cache paths.
Area audits use geometry; cropland-weight conservation remains a separate test
when comparing sampling designs.
