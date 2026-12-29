import ast
import json
import math
import os
import shutil
import subprocess
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box, mapping

from tests.helpers.discovery import find_rscript

ROOT = Path(__file__).resolve().parents[1]


def _python_mask_function(tmp_path):
    tree = ast.parse((ROOT / "dssat_main_pipeline.py").read_text(encoding="utf-8"))
    fn = next(
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "apply_cropland_mask"
    )
    namespace = {
        "os": os, "math": math, "np": np, "gpd": gpd, "Point": Point,
        "box": box, "mapping": mapping,
        "_resolve_optional_path": lambda value: str(value),
        "POINT_SHAPEFILE_PATH": str(tmp_path / "python_mask.shp"),
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(ROOT / "dssat_main_pipeline.py"), "exec"), namespace)
    return namespace["apply_cropland_mask"]


def _fixture(tmp_path):
    raster = tmp_path / "crop.tif"
    values = np.zeros((4, 4), dtype=np.uint8)
    values[:, 0] = 82
    with rasterio.open(
        raster, "w", driver="GTiff", height=4, width=4, count=1,
        dtype=values.dtype, crs="EPSG:3857", transform=from_origin(0, 4, 1, 1),
        nodata=255,
    ) as dst:
        dst.write(values, 1)
    points = gpd.GeoDataFrame(
        {"ID": ["00000001"], "LAT": [0.0], "LONG": [0.0]},
        geometry=[Point(2, 2)], crs="EPSG:3857",
    )
    boundary = gpd.GeoDataFrame(
        {"name": ["half-cell"]}, geometry=[box(0, 0, 2, 4)], crs="EPSG:3857"
    )
    return raster, points, boundary


def test_boundary_clipping_and_anchor_relocation_python(tmp_path):
    raster, points, boundary = _fixture(tmp_path)
    apply_mask = _python_mask_function(tmp_path)
    clipped = apply_mask(
        points, raster, 4, [82], filter_basis="cell_fraction",
        boundary_gdf=boundary, clip_to_boundary=True, relocate_anchor=True,
        strict=True,
    )
    assert len(clipped) == 1
    assert clipped.iloc[0].crop_frac == pytest.approx(0.5)
    assert clipped.iloc[0].full_ha == pytest.approx(16 / 10000)
    assert clipped.iloc[0].cell_ha == pytest.approx(8 / 10000, abs=1e-4)
    assert clipped.iloc[0].crop_ha == pytest.approx(4 / 10000, abs=1e-4)
    assert clipped.iloc[0].anchor_mv == 1
    assert clipped.geometry.iloc[0].x == pytest.approx(0.5)
    assert 1.5 <= clipped.geometry.iloc[0].y <= 2.5

    complete = apply_mask(
        points, raster, 4, [82], filter_basis="cell_fraction",
        boundary_gdf=boundary, clip_to_boundary=False, relocate_anchor=False,
        strict=True,
    )
    assert complete.iloc[0].crop_frac == pytest.approx(0.25)
    assert complete.iloc[0].cell_ha == pytest.approx(16 / 10000, abs=1e-4)
    assert complete.iloc[0].anchor_mv == 0


def test_boundary_clipping_and_anchor_relocation_r_matches_python(tmp_path):
    rscript = find_rscript()
    if rscript is None:
        pytest.skip("Rscript is not installed")
    probe = subprocess.run(
        [rscript, "--vanilla", "-e", "quit(status=if(requireNamespace('sf',quietly=TRUE)&&requireNamespace('terra',quietly=TRUE))0 else 1)"],
        check=False,
    )
    if probe.returncode:
        pytest.skip("R sf/terra packages are not installed")

    raster, points, boundary = _fixture(tmp_path)
    apply_mask = _python_mask_function(tmp_path)
    py = apply_mask(
        points, raster, 4, [82], filter_basis="cell_fraction",
        boundary_gdf=boundary, clip_to_boundary=True, relocate_anchor=True,
        strict=True,
    ).iloc[0]
    r_code = f"""
    library(sf)
    library(terra)
    parsed <- parse(file={json.dumps(str(ROOT / 'dssat_main_pipeline.R'))})
    hit <- which(vapply(parsed, function(x) grepl('^apply_cropland_mask <- function', paste(deparse(x), collapse=' ')), logical(1)))
    eval(parsed[[hit]])
    resolve_optional_path <- function(path) path
    POINT_SHAPEFILE_PATH <- {json.dumps(str(tmp_path / 'r_mask.shp'))}
    pts <- st_sf(ID='00000001', LAT=0, LONG=0, geometry=st_sfc(st_point(c(2,2)), crs=3857))
    boundary <- st_sf(name='half-cell', geometry=st_sfc(st_polygon(list(matrix(c(0,0,2,0,2,4,0,4,0,0), ncol=2, byrow=TRUE))), crs=3857))
    out <- apply_cropland_mask(pts, {json.dumps(str(raster))}, 4, c(82), strict=TRUE,
      filter_basis='cell_fraction', boundary_sf=boundary,
      clip_to_boundary=TRUE, relocate_anchor=TRUE)
    xy <- st_coordinates(out)
    cat(jsonlite::toJSON(list(crop_frac=out$crop_frac[[1]], full_ha=out$full_ha[[1]],
      cell_ha=out$cell_ha[[1]], crop_ha=out$crop_ha[[1]], anchor_mv=out$anchor_mv[[1]],
      anchor_km=out$anchor_km[[1]], x=xy[1,1], y=xy[1,2]), auto_unbox=TRUE))
    """
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".R", delete=False) as tf:
        tf.write(r_code)
        tf_path = tf.name
    try:
        result = subprocess.run(
            [rscript, "--vanilla", tf_path], cwd=ROOT,
            check=False, capture_output=True, text=True,
        )
    finally:
        if os.path.exists(tf_path):
            os.unlink(tf_path)
    assert result.returncode == 0, result.stderr
    got = json.loads(result.stdout[result.stdout.index("{"):])
    assert got["crop_frac"] == pytest.approx(float(py.crop_frac))
    assert got["full_ha"] == pytest.approx(float(py.full_ha))
    assert got["cell_ha"] == pytest.approx(float(py.cell_ha), abs=1e-4)
    assert got["crop_ha"] == pytest.approx(float(py.crop_ha), abs=1e-4)
    assert got["anchor_mv"] == int(py.anchor_mv)
    assert got["x"] == pytest.approx(py.geometry.x)
    assert got["y"] == pytest.approx(py.geometry.y)


def _gap_raster(tmp_path):
    # Left column cropland, right column a raster gap; the raster ends at x = 4.
    raster = tmp_path / "gap.tif"
    values = np.zeros((4, 4), dtype=np.uint8)
    values[:, 0], values[:, 3] = 82, 255
    with rasterio.open(raster, "w", driver="GTiff", height=4, width=4, count=1, dtype=values.dtype,
                       crs="EPSG:3857", transform=from_origin(0, 4, 1, 1), nodata=255) as dst:
        dst.write(values, 1)
    return raster


# A 4 m cell on the raster, and one that reaches 1 m beyond its edge.
@pytest.mark.parametrize("x, noncrop, exclude", [(2, 0.25, 1 / 3), (1, 0.25, 1 / 3)])
def test_raster_gaps_are_not_cropland(tmp_path, x, noncrop, exclude):
    raster = _gap_raster(tmp_path)
    points = gpd.GeoDataFrame({"ID": ["00000001"], "LAT": [0.0], "LONG": [0.0]},
                              geometry=[Point(x, 2)], crs="EPSG:3857")
    apply_mask = _python_mask_function(tmp_path)
    got = {mode: apply_mask(points, raster, 4, [82], strict=True, clip_to_boundary=False,
                            nodata_as=mode).iloc[0].crop_frac for mode in ("noncrop", "exclude")}
    assert got == pytest.approx({"noncrop": noncrop, "exclude": exclude})

    rscript = find_rscript()
    if rscript is None:
        pytest.skip("Rscript is not installed")
    script = tmp_path / "gap.R"
    script.write_text(f"""
    if (!requireNamespace("sf", quietly=TRUE) || !requireNamespace("terra", quietly=TRUE)) quit(status=3)
    library(sf)
    parsed <- parse(file={json.dumps(str(ROOT / 'dssat_main_pipeline.R'))})
    hit <- which(vapply(parsed, function(x) grepl('^apply_cropland_mask <- function', paste(deparse(x), collapse=' ')), logical(1)))
    eval(parsed[[hit]])
    resolve_optional_path <- function(path) path
    POINT_SHAPEFILE_PATH <- {json.dumps(str(tmp_path / 'r_gap.shp'))}
    pts <- st_sf(ID='00000001', LAT=0, LONG=0, geometry=st_sfc(st_point(c({x},2)), crs=3857))
    for (mode in c("noncrop", "exclude"))
      cat("FRAC", format(apply_cropland_mask(pts, {json.dumps(str(raster))}, 4, 82, strict=TRUE,
        clip_to_boundary=FALSE, nodata_as=mode)$crop_frac, digits=10), "\\n")
    """, encoding="utf-8")
    done = subprocess.run([rscript, "--vanilla", str(script)], capture_output=True, text=True)
    if done.returncode == 3:
        pytest.skip("R sf/terra packages are not installed")
    assert done.returncode == 0, done.stderr
    values = [float(line.split()[1]) for line in done.stdout.splitlines() if line.startswith("FRAC")]
    assert values == pytest.approx([noncrop, exclude])


def test_cells_that_cut_through_pixels_get_the_same_fraction_in_both_languages(tmp_path):
    # Real grid cells do not line up with the raster. Pixels that only touch the cell
    # edge must not count: with them, a 100 m cell of 30 m pixels exceeds 1.0 here.
    raster = tmp_path / "unaligned.tif"
    values = np.where(np.random.default_rng(3).random((60, 60)) < 0.8, 82, 1).astype(np.uint8)
    with rasterio.open(raster, "w", driver="GTiff", height=60, width=60, count=1, dtype=values.dtype,
                       crs="EPSG:5070", transform=from_origin(0, 1800, 30, 30), nodata=255) as dst:
        dst.write(values, 1)
    xy = [(307.0, 411.0), (907.0, 911.0), (1307.0, 611.0)]
    points = gpd.GeoDataFrame({"ID": ["00000001", "00000002", "00000003"], "LAT": 0.0, "LONG": 0.0},
                              geometry=[Point(*p) for p in xy], crs="EPSG:5070")
    apply_mask = _python_mask_function(tmp_path)
    centres = np.arange(60) * 30 + 15.0
    expected, got = [], []
    for size in (100, 500):
        for x, y in xy:
            cols = np.abs(centres - x) < size / 2
            rows = np.abs(1800 - centres - y) < size / 2
            expected.append((values[np.ix_(rows, cols)] == 82).mean())
        for mode in ("noncrop", "exclude"):
            fractions = apply_mask(points, raster, size, [82], strict=True, clip_to_boundary=False,
                                   nodata_as=mode).crop_frac.tolist()
            assert fractions == pytest.approx(expected[-3:])
            got += fractions

    rscript = find_rscript()
    if rscript is None:
        pytest.skip("Rscript is not installed")
    script = tmp_path / "unaligned.R"
    script.write_text(f"""
    if (!requireNamespace("sf", quietly=TRUE) || !requireNamespace("terra", quietly=TRUE)) quit(status=3)
    library(sf)
    parsed <- parse(file={json.dumps(str(ROOT / 'dssat_main_pipeline.R'))})
    hit <- which(vapply(parsed, function(x) grepl('^apply_cropland_mask <- function', paste(deparse(x), collapse=' ')), logical(1)))
    eval(parsed[[hit]])
    resolve_optional_path <- function(path) path
    POINT_SHAPEFILE_PATH <- {json.dumps(str(tmp_path / 'r_unaligned.shp'))}
    pts <- st_sf(ID=c('00000001', '00000002', '00000003'), LAT=0, LONG=0, geometry=st_sfc(
      {", ".join(f"st_point(c({x},{y}))" for x, y in xy)}, crs=5070))
    for (size in c(100, 500)) for (mode in c("noncrop", "exclude")) {{
      out <- apply_cropland_mask(pts, {json.dumps(str(raster))}, size, 82, strict=TRUE,
        clip_to_boundary=FALSE, relocate_anchor=TRUE, nodata_as=mode)
      cat("FRAC", format(out$crop_frac, digits=10), "\\n")
      moved <- abs(st_coordinates(out) - st_coordinates(pts))
      cat("INSIDE", all(moved <= size / 2), "\\n")
    }}
    """, encoding="utf-8")
    done = subprocess.run([rscript, "--vanilla", str(script)], capture_output=True, text=True)
    if done.returncode == 3:
        pytest.skip("R sf/terra packages are not installed")
    assert done.returncode == 0, done.stderr
    lines = [line.split() for line in done.stdout.splitlines()]
    assert [float(v) for line in lines if line[0] == "FRAC" for v in line[1:]] == pytest.approx(got)
    assert [line[1] for line in lines if line[0] == "INSIDE"] == ["TRUE"] * 4
