"""Exercise both complete gridded drivers using local, derived test inputs.

Requires a DSSAT installation with an adjacent support profile and installed R
packages. This is a synthetic software check, not scientific field validation.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point
import yaml

from cropmodel_data import rebuild_soil_files_from_mapping
from cropmodel_data.discovery import find_dssat, find_rscript
from cropmodel_data.weather_repair import repair_weather_file_missing_values


def validate(binary, output, rscript=None):
    root = Path(__file__).resolve().parents[2]
    driver = root / "workflows/gridded"
    fixture = driver / "tests/fixtures/dssat_model_smoke"
    executable, r = find_dssat(binary), find_rscript(rscript)
    if not executable or not r:
        raise RuntimeError("DSSAT and Rscript must be installed; supply absolute paths")
    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=False)
    points = out / "points.shp"
    gpd.GeoDataFrame(
        {"ID": ["00000001"], "LAT": [43.102691], "LONG": [-92.937244]},
        geometry=[Point(-92.937244, 43.102691)], crs="EPSG:4326",
    ).to_file(points)
    generated = out / "generated_soil"
    rebuild_soil_files_from_mapping(
        root / "packages/cropmodel_data/tests/fixtures/soil_mapping_rebuild.csv",
        generated, "SSURGO",
    )
    config = dict(
        # The committed soil fixture comes from another site, so name the cache explicitly.
        project_name="audit", cache_identity="synthetic", output_root_dir=str(out / "python"),
        use_existing_point_shapefile=True, existing_point_shapefile_path=str(points),
        run_step_1_soils=False, run_step_2_weather=False, run_dssat_execution=True,
        soil_source="SSURGO_ALDERMAN", weather_source="NASA_POWER",
        weather_start_year=1992, weather_end_year=1992,
        template_file_name="UFGA9201.MZX", treatment_start=1, treatment_end=1,
        dssat_cores=1, soil_cores=1, weather_cores=1, cleanup_run_folders=False,
    )
    config_file = out / "config.yml"
    config_file.write_text(yaml.safe_dump(config))
    env = dict(os.environ, DSSAT_CONFIG_FILE=str(config_file),
               DSSAT_EXE=executable, MPLBACKEND="Agg")
    # Obtain naming from the real driver's configuration, without running it.
    names_script = (
        "import runpy,json; d=runpy.run_path(" + repr(str(driver / "dssat_main_pipeline.py")) + "); "
        "print(json.dumps({k:d[k] for k in ['SOIL_BASENAME','WEATHER_DIR_NAME']}))"
    )
    names_output = subprocess.run(
        [sys.executable, "-c", names_script], env=env,
        check=True, capture_output=True, text=True, timeout=60,
    ).stdout
    names = json.loads(names_output.strip().splitlines()[-1])
    results = {}
    for language, command, filename in (
        ("python", [sys.executable], "dssat_main_pipeline.py"),
        ("r", [r, "--vanilla"], "dssat_main_pipeline.R"),
    ):
        config["output_root_dir"] = str(out / language)
        config_file.write_text(yaml.safe_dump(config))
        weather = out / language / "weather" / names["WEATHER_DIR_NAME"]
        soils = out / language / "soil" / (names["SOIL_BASENAME"] + "_individual_SOL")
        weather.mkdir(parents=True)
        soils.mkdir(parents=True)
        shutil.copyfile(fixture / "00000001.WTH", weather / "00000001.WTH")
        # The old smoke weather has one missing SRAD day. Repair the derived
        # copy using the owned bounded-gap routine; retain a record of the change.
        repaired = repair_weather_file_missing_values(
            weather / "00000001.WTH", variables=["SRAD"],
        )
        repaired.to_csv(out / (language + "-weather-repair.csv"), index=False)
        shutil.copyfile(generated / "00000001.SOL", soils / "00000001.SOL")
        pd.DataFrame({"ID": ["00000001"], "SOIL_ID": ["00000001"]}).to_csv(
            soils.parent / (names["SOIL_BASENAME"] + ".CSV"), index=False,
        )
        with (out / (language + ".log")).open("w") as log:
            subprocess.run(command + [str(driver / filename)], cwd=driver, env=env,
                           stdout=log, stderr=subprocess.STDOUT, check=True, timeout=180)
        csv = list((out / language / "results").glob("*_results.csv"))
        if len(csv) != 1:
            raise AssertionError(f"Expected one result table from {language}, got {csv}")
        results[language] = pd.read_csv(csv[0])
        assert len(results[language]) == 1
        # Both drivers skip the spatial map for a single point.
        if list((out / language / "results").glob("*yield_map*.png")):
            raise AssertionError(f"{language} drew a yield map for a single point")
    pd.testing.assert_frame_equal(results["python"], results["r"], check_dtype=False)
    report = {
        "passed": True, "scope": "Complete R/Python one-point DSSAT pipelines; synthetic inputs",
        "matching_columns": len(results["python"].columns),
        "yield_kg_ha": float(results["python"].final_grain_kg_ha.iloc[0]),
        "single_point_maps_skipped": True,
        "input_note": "Committed soil mapping rebuilt; one missing SRAD day repaired in derived weather only",
    }
    (out / "gridded-validation.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("output", help="New output directory; existing directories are refused")
    parser.add_argument("--rscript")
    args = parser.parse_args()
    validate(args.binary, args.output, args.rscript)
