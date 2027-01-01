"""Offline end-to-end check that both drivers keep the inputs of two areas apart."""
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
from shapely.geometry import Point, box

from cropmodel_data import point_set_key
from cropmodel_data.discovery import find_rscript

ROOT = Path(__file__).resolve().parents[1]
IOWA, GEORGIA = (42.0, -93.6), (31.5, -84.2)


def _executable(language):
    if language == "python":
        return [sys.executable]
    rscript = find_rscript()
    if not rscript:
        pytest.skip("Rscript unavailable")
    probe = subprocess.run(
        [rscript, "--vanilla", "-e",
         "quit(status=if(requireNamespace('cropmodelruntime',quietly=TRUE) && "
         "requireNamespace('cropmodeldata',quietly=TRUE) && "
         "'resolve_input_cache_name' %in% getNamespaceExports('cropmodeldata')) 0 else 42)"],
        capture_output=True, timeout=600)
    if probe.returncode == 42:
        if os.environ.get("CROPMODEL_REQUIRE_R_PARITY") == "1":
            pytest.fail("Install updated native packages for workflow test")
        pytest.skip("Updated native packages not installed")
    assert probe.returncode == 0, probe.stderr
    return [rscript, "--vanilla"]


def _write_inputs(out, suffix, lat, lon):
    weather = out / "weather" / ("demo_1km_NASA_POWER" + suffix)
    soil = out / "soil" / ("demo_1km_SSURGO" + suffix + "_individual_SOL")
    weather.mkdir(parents=True)
    soil.mkdir(parents=True)
    (weather / "00000001.WTH").write_text(
        "$WEATHER DATA: test\n@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT\n"
        f"  NASA {lat:8.4f} {lon:9.4f}   -99  10.0  15.0   2.0   2.0\n"
        "@  DATE  SRAD  TMAX  TMIN  RAIN\n2001001  15.0  20.0  10.0   2.0\n")
    (soil / "00000001.SOL").write_text(
        "*SOILS: test\n\n*00000001  SSURGO  SIL  200 test\n"
        "@SITE        COUNTRY          LAT     LONG SCS FAMILY\n"
        f" 00000001    USA         {lat:8.3f} {lon:8.3f} test\n")


@pytest.mark.parametrize("language", ["python", "R"])
def test_second_area_under_one_project_name_never_uses_the_first_areas_inputs(tmp_path, language):
    command = _executable(language) + [
        str(ROOT / ("dssat_main_pipeline." + ("py" if language == "python" else "R")))]
    out = tmp_path / "out"

    def run(location):
        lat, lon = location
        points = tmp_path / "points.shp"
        gpd.GeoDataFrame({"ID": ["00000001"], "LAT": [lat], "LONG": [lon]},
                         geometry=[Point(lon, lat)], crs=4326).to_file(points)
        config = tmp_path / "config.yml"
        config.write_text(json.dumps(dict(
            project_name="demo", grid_spacing_meters=1000, output_root_dir=str(out),
            use_existing_point_shapefile=True, existing_point_shapefile_path=str(points),
            weather_source="NASA_POWER", soil_source="SSURGO", use_cropland_mask=False,
            dssat_exe_path=sys.executable, soil_cores=1, weather_cores=1, dssat_cores=1,
            run_step_1_soils=False, run_step_2_weather=False, download_only=True,
            run_dssat_execution=False)))
        result = subprocess.run(command, cwd=ROOT, env=dict(os.environ, DSSAT_CONFIG_FILE=str(config)),
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        return result.returncode, result.stdout + result.stderr

    _write_inputs(out, "", *IOWA)
    code, log = run(IOWA)
    assert code == 0, log
    assert "soil=demo_1km_SSURGO  weather=demo_1km_NASA_POWER\n" in log

    code, log = run(GEORGIA)
    assert code != 0 and "belongs to another location" in log

    key = "_" + point_set_key(["00000001"], [GEORGIA[0]], [GEORGIA[1]])
    _write_inputs(out, key, *GEORGIA)
    code, log = run(GEORGIA)
    assert code == 0, log
    assert f"soil=demo_1km_SSURGO{key}  weather=demo_1km_NASA_POWER{key}\n" in log


@pytest.mark.parametrize("language", ["python", "R"])
def test_moved_cropland_anchor_gets_inputs_for_its_new_location(tmp_path, language):
    command = _executable(language) + [
        str(ROOT / ("dssat_main_pipeline." + ("py" if language == "python" else "R")))]
    out, shapes, raster = tmp_path / "out", tmp_path / "shapes", tmp_path / "crop.tif"
    shapes.mkdir()
    gpd.GeoDataFrame({"NAME": ["test"]}, geometry=[box(0, 0, 1000, 1000)], crs=5070).to_file(shapes / "boundary.shp")
    # The only cropland pixel is the anchor: first west, then 500 m further east.
    old, new = [gpd.GeoSeries([Point(x, 550)], crs=5070).to_crs(4326).iloc[0] for x in (250, 750)]
    lucas = tmp_path / "lucas.csv"
    lucas.write_text("POINTID,TH_LAT,TH_LONG,clay,sand,silt,OC,pH_H2O\n" + "".join(
        f"{name},{p.y},{p.x},{clay},40,{60 - clay},12,6.5\n" for name, p, clay in (("W", old, 10), ("E", new, 30))))
    config = tmp_path / "config.yml"
    config.write_text(json.dumps(dict(
        project_name="demo", input_root_dir=str(tmp_path), output_root_dir=str(out), shapefile_dir=str(shapes),
        boundary_shapefile_name="boundary.shp", state_name_filter=["test"], grid_spacing_meters=1000,
        master_grid_spacing_meters=1000, use_master_grid=True, master_grid_crs="EPSG:5070",
        master_grid_origin_x=500, master_grid_origin_y=500, use_cropland_mask=True,
        cropland_raster_file="crop.tif", cropland_min_fraction=0, cropland_relocate_anchor=True,
        soil_source="LUCAS", lucas_csv=str(lucas), weather_source="NASA_POWER", dssat_exe_path=sys.executable,
        soil_cores=1, weather_cores=1, dssat_cores=1, run_step_1_soils=True, run_step_2_weather=False,
        download_only=True, run_dssat_execution=False)))

    def run(column):
        data = np.ones((10, 10), dtype="uint8")
        data[4, column] = 82
        with rasterio.open(raster, "w", driver="GTiff", width=10, height=10, count=1, dtype="uint8",
                           crs=5070, transform=from_origin(0, 1000, 100, 100)) as dst:
            dst.write(data, 1)
        result = subprocess.run(command, cwd=ROOT, env=dict(os.environ, DSSAT_CONFIG_FILE=str(config)),
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        log = result.stdout + result.stderr
        assert result.returncode == 0, log
        return log

    assert "soil=demo_1km_LUCAS  weather=demo_1km_NASA_POWER\n" in run(2)
    first, = (out / "soil" / "demo_1km_LUCAS_individual_SOL").glob("*.SOL")
    before = first.read_bytes()
    assert f"{old.y:8.3f} {old.x:8.3f}".encode() in before and b" 10.0 " in before

    log = run(7)
    key = "_" + point_set_key([first.stem], [new.y], [new.x])
    assert f"soil=demo_1km_LUCAS{key}  weather=" in log, log
    moved = (out / "soil" / f"demo_1km_LUCAS{key}_individual_SOL" / first.name).read_text()
    assert f"{new.y:8.3f} {new.x:8.3f}" in moved and " 30.0 " in moved
    assert first.read_bytes() == before

    assert "soil=demo_1km_LUCAS  weather=" in run(2)
    assert first.read_bytes() == before


@pytest.mark.parametrize("language", ["python", "R"])
def test_an_excluded_point_is_tried_again_after_it_moved(tmp_path, language):
    command = _executable(language) + [
        str(ROOT / ("dssat_main_pipeline." + ("py" if language == "python" else "R")))]
    out, points, lucas = tmp_path / "out", tmp_path / "points.shp", tmp_path / "lucas.csv"
    lucas.write_text("POINTID,TH_LAT,TH_LONG,clay,sand,silt,OC,pH_H2O\n"
                     "A,50.0,8.0,10,40,50,12,6.5\nB,50.1,8.1,30,40,30,12,6.5\n")
    config = tmp_path / "config.yml"
    config.write_text(json.dumps(dict(
        project_name="demo", grid_spacing_meters=1000, output_root_dir=str(out),
        use_existing_point_shapefile=True, existing_point_shapefile_path=str(points),
        soil_source="LUCAS", lucas_csv=str(lucas), weather_source="NASA_POWER", use_cropland_mask=False,
        dssat_exe_path=sys.executable, soil_cores=1, weather_cores=1, dssat_cores=1, soil_download_retries=1,
        run_step_1_soils=True, run_step_2_weather=False, download_only=True, run_dssat_execution=False)))
    ids, outside, covered = ["00000001", "00000002"], (30.0, 8.1), (50.1, 8.1)

    def run(second):
        lats, lons = [50.0, second[0]], [8.0, second[1]]
        gpd.GeoDataFrame({"ID": ids, "LAT": lats, "LONG": lons},
                         geometry=[Point(xy) for xy in zip(lons, lats)], crs=4326).to_file(points)
        result = subprocess.run(command, cwd=ROOT, env=dict(os.environ, DSSAT_CONFIG_FILE=str(config)),
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        log = result.stdout + result.stderr
        assert result.returncode == 0, log
        return log

    def profiles(name):
        return sorted(path.stem for path in (out / "soil" / (name + "_individual_SOL")).glob("*.SOL"))

    assert "soil=demo_1km_LUCAS  weather=" in run(outside)
    excluded = json.loads((out / "soil" / "demo_1km_LUCAS_unresolvable.json").read_text())
    assert excluded["00000002"]["status"] == "permanent" and profiles("demo_1km_LUCAS") == ids[:1]

    moved = "demo_1km_LUCAS_" + point_set_key(ids, [50.0, covered[0]], [8.0, covered[1]])
    log = run(covered)
    assert f"soil={moved}  weather=" in log, log
    assert profiles(moved) == ids

    assert "soil=demo_1km_LUCAS  weather=" in run(outside)
    assert profiles("demo_1km_LUCAS") == ids[:1]
