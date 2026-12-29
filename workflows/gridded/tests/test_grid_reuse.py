"""A saved cropland grid is reused only while its settings and input files are unchanged."""
import json
import os
from pathlib import Path
import subprocess
import sys

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from cropmodel_data.discovery import find_rscript
from tests.helpers.discovery import require_r_packages

ROOT = Path(__file__).resolve().parents[1]


def _write_raster(path, crop_columns):
    # Ten 100 m columns; the last one is a raster gap.
    data = np.ones((10, 10), dtype="uint8")
    data[:, :crop_columns], data[:, 9] = 82, 255
    with rasterio.open(path, "w", driver="GTiff", width=10, height=10, count=1, dtype="uint8",
                       crs=5070, transform=from_origin(0, 1000, 100, 100), nodata=255) as dst:
        dst.write(data, 1)


@pytest.mark.parametrize("language", ["python", "R"])
def test_changed_inputs_rebuild_the_saved_cropland_grid(tmp_path, language):
    executable = sys.executable if language == "python" else find_rscript()
    if not executable:
        pytest.skip("Rscript unavailable")
    if language == "R":
        require_r_packages(executable, ["cropmodeldata", "cropmodelruntime", "sf", "terra", "dplyr"])
    shapes, out, raster = tmp_path / "shapes", tmp_path / "outputs", tmp_path / "crop.tif"
    shapes.mkdir()
    gpd.GeoDataFrame({"NAME": ["test"]}, geometry=[box(0, 0, 1000, 1000)], crs=5070).to_file(shapes / "boundary.shp")
    _write_raster(raster, 3)
    # input_root_dir differs from the code folder, and the raster path is relative to it.
    base = dict(project_name="grid_reuse", input_root_dir=str(tmp_path), output_root_dir=str(out),
                shapefile_dir=str(shapes), boundary_shapefile_name="boundary.shp", state_name_filter=["test"],
                grid_spacing_meters=1000, master_grid_spacing_meters=1000, use_master_grid=True,
                master_grid_crs="EPSG:5070", master_grid_origin_x=500, master_grid_origin_y=500,
                use_cropland_mask=True, cropland_raster_file="crop.tif", weather_source="NASA_POWER",
                soil_source="GNATSGO", dssat_exe_path=sys.executable, soil_cores=1, weather_cores=1,
                dssat_cores=1, run_step_1_soils=False, run_step_2_weather=False, download_only=True,
                run_dssat_execution=False, input_fallback_enabled=False)
    config = tmp_path / "config.json"
    env = dict(os.environ, DSSAT_CONFIG_FILE=str(config), DSSAT_EXE=sys.executable, PYTHONUTF8="1", MPLBACKEND="Agg")
    cmd = [executable] + (["--vanilla"] if language == "R" else []) + [
        str(ROOT / ("dssat_main_pipeline." + ("py" if language == "python" else "R")))]

    def run(**changes):
        config.write_text(json.dumps(dict(base, **changes)))
        done = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
        assert done.returncode == 0, done.stdout + done.stderr
        saved, = out.rglob("*_cropland_82_*.shp")
        manifest = saved.with_suffix(".grid-provenance.json")
        reused = "Reusing existing derived grid" in done.stdout + done.stderr
        return reused, float(gpd.read_file(saved).crop_frac.iloc[0]), manifest

    reused, fraction, manifest = run()
    assert not reused and fraction == pytest.approx(3 / 10)
    assert run()[:2] == (True, pytest.approx(3 / 10))
    assert run(cropland_nodata="exclude")[:2] == (False, pytest.approx(3 / 9))
    _write_raster(raster, 6)
    assert run(cropland_nodata="exclude")[:2] == (False, pytest.approx(6 / 9))
    # Grids saved by versions without the record are rebuilt too.
    manifest.unlink()
    assert not run(cropland_nodata="exclude")[0]
    assert manifest.exists()
    # A missing raster keeps all cells and must not be recorded as the source of the saved grid.
    raster.unlink()
    run(cropland_nodata="exclude")
    assert not manifest.exists()
