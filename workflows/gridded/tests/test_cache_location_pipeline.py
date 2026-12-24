"""Offline end-to-end check that both drivers keep the inputs of two areas apart."""
import json
import os
from pathlib import Path
import subprocess
import sys

import geopandas as gpd
import pytest
from shapely.geometry import Point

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
