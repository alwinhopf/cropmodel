#!/usr/bin/env python3
# File: tests/test_smoke.py
# ---------------------------------------------------------------------------
# OFFLINE smoke test — runs in CI with no internet and no DSSAT install.
#
# It exercises the parts of the pipeline that can be validated without live
# APIs or the DSSAT executable:
#   1. config_loader: YAML load + cfg_get fallback semantics.
#   2. All helper modules import cleanly.
#   3. The DSSAT .WTH writer produces a well-formed file. We monkeypatch the
#      Open-Meteo network call to return a synthetic 2-year daily frame, so the
#      formatting / TAV / AMP / column-width logic is tested deterministically.
#
# Run:  python tests/test_smoke.py     (exit 0 = pass)
#   or: pytest tests/test_smoke.py
# ---------------------------------------------------------------------------

import pathlib
from importlib.resources import files as package_files
import os
import subprocess
import sys
import tempfile

import pandas as pd

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
_WORKSPACE = os.path.dirname(_REPO)
sys.path.insert(0, _REPO)
sys.path.insert(0, os.path.join(_REPO, "python_scripts"))



# ---------------------------------------------------------------------------
# pytest tests
# ---------------------------------------------------------------------------

def test_config_loader_missing_key():
    from config_loader import cfg_get
    assert cfg_get("__definitely_missing__", "DEF") == "DEF"


def test_config_loader_weather_source():
    from config_loader import cfg_get
    ws = cfg_get("weather_source", "DAYMET")
    assert isinstance(ws, str) and ws


def test_agera5_compact_cache_defaults_and_engine_plumbing():
    from config_loader import cfg_get

    assert cfg_get("agera5_backend", None) == "timeseries"
    assert cfg_get("agera5_data_format", None) == "csv"
    assert float(cfg_get("agera5_timeseries_chunk_degrees", -1)) == 0.1
    for driver in ("dssat_main_pipeline.R", "dssat_main_pipeline.py"):
        text = pathlib.Path(os.path.join(_REPO, driver)).read_text(encoding="utf-8")
        assert "agera5_backend" in text
        assert "agera5_data_format" in text
        assert "agera5_timeseries_chunk_degrees" in text
        assert "weather_required_columns" in text
        assert all(column in text for column in ("TDEW", "RH2M", "WIND"))


def test_module_imports():
    # These may pull optional heavy deps at import time; skip if absent.
    optional_modules = {"cropmodel_data.weather_gridmet",          # xarray
                        "cropmodel_data.weather_nasapower_chirps",  # imports weather_nasapower; xarray lazy
                        "cropmodel_data.weather_chirps_v3",         # imports weather_nasapower; xarray lazy
                        "cropmodel_data.weather_agera5",            # numpy/pandas; cdsapi+xarray lazy
                        "cropmodel_data.soil_hwsd"}                 # imports soil_soilgrids_online
    for mod in ["cropmodel_data.weather_daymet", "cropmodel_data.weather_nasapower", "cropmodel_data.weather_gridmet",
                "cropmodel_data.weather_openmeteo", "cropmodel_data.weather_nasapower_chirps",
                "cropmodel_data.weather_chirps_v3", "cropmodel_data.weather_agera5", "cropmodel_data.soil_hwsd"]:
        try:
            __import__(mod)
        except ModuleNotFoundError:
            if mod in optional_modules:
                pass  # optional heavy dep missing; fine for the offline smoke test
            else:
                raise
        except Exception as exc:
            raise AssertionError(f"import {mod} failed: {exc}") from exc


def test_mpi_runner_help_without_mpi_runtime():
    """The CLI help must work before the optional cluster MPI import."""
    runner = os.path.join(_REPO, "hpc", "dssat_mpi_runner.py")
    result = subprocess.run(
        [sys.executable, runner, "--help"],
        cwd=_REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "--base_dir" in result.stdout
    assert "--merge_mode" in result.stdout


def test_carinata_rotation_nitrogen_management():
    """The 80-treatment template must keep labels and actual N factors aligned."""
    template = str(package_files("cropmodel_runtime").joinpath("templates/CARINATA1984.SQX"))
    lines = pathlib.Path(template).read_text(encoding="utf-8").splitlines()

    start = next(i for i, line in enumerate(lines) if line.startswith("*TREATMENTS")) + 2
    end = next(i for i in range(start, len(lines)) if lines[i].startswith("*CULTIVARS"))
    treatment_rows = [line for line in lines[start:end] if line and line[0] != "@"]
    assert len(treatment_rows) == 80 * 6

    simulation_options = {}
    for i, line in enumerate(lines[:-1]):
        if line.startswith("@N OPTIONS"):
            fields = lines[i + 1].split()
            simulation_options[int(fields[0])] = fields

    carinata_factors = {"150N": 6, "100N": 4, "50N": 2, "0N": 0}
    for line in treatment_rows:
        fertilizer_factor = int(line[52:55])
        if "Corn" in line:
            assert "200N" in line and fertilizer_factor == 7
        elif "Cotton" in line:
            assert "120N" in line and fertilizer_factor == 5
        elif "Soybean" in line or "Peanut" in line:
            assert "  0N" in line and fertilizer_factor == 0
            simulation_factor = int(line[70:73])
            assert simulation_options[simulation_factor][4] == "Y"
        elif "Carinata" in line:
            label = next(label for label in carinata_factors if label in line)
            assert fertilizer_factor == carinata_factors[label]

    fert_start = lines.index("*FERTILIZERS (INORGANIC)") + 2
    fert_end = next(i for i in range(fert_start, len(lines)) if lines[i].startswith("*TILLAGE"))
    totals = {}
    for line in lines[fert_start:fert_end]:
        fields = line.split()
        if fields:
            totals[int(fields[0])] = totals.get(int(fields[0]), 0) + int(fields[5])
    assert {level: totals[level] for level in (2, 4, 5, 6, 7)} == {
        2: 50, 4: 100, 5: 120, 6: 150, 7: 200,
    }


def test_carinata_two_level_fields_are_grouped_by_header_tier():
    """DSSAT requires all field rows under tier 1, then all rows under tier 2."""
    for filename in ("CARINATA1984.SQX", "CARINATA.SQX"):
        template = str(package_files("cropmodel_runtime").joinpath("templates", filename))
        lines = pathlib.Path(template).read_text(encoding="utf-8").splitlines()
        start = lines.index("*FIELDS")
        end = lines.index("*INITIAL CONDITIONS")
        field_lines = [line for line in lines[start + 1:end] if line.strip()]

        assert len(field_lines) == 6
        assert field_lines[0].startswith("@L ID_FIELD WSTA")
        assert [int(field_lines[i].split()[0]) for i in (1, 2)] == [1, 2]
        assert field_lines[3].startswith("@L ...........XCRD")
        assert [int(field_lines[i].split()[0]) for i in (4, 5)] == [1, 2]
        assert "FH101" in field_lines[4]
        assert "FH102" in field_lines[5]


def _make_fake_fetch():
    def _fake_fetch(lat, lon, start, end, retries=4, backoff=5.0):
        dates = pd.date_range(start, end, freq="D")
        n = len(dates)
        df = pd.DataFrame({
            "time": dates,
            "temperature_2m_max": [20.0 + (i % 10) for i in range(n)],
            "temperature_2m_min": [8.0 + (i % 5) for i in range(n)],
            "precipitation_sum": [0.0 if i % 3 else 5.0 for i in range(n)],
            "shortwave_radiation_sum": [18.0 for _ in range(n)],
            # The v0.4.0 tag used the Open-Meteo daily maximum; current source
            # uses the scientifically appropriate daily mean and converts 10 m
            # to 2 m.
            # This writer-format smoke fixture supplies both response schemas
            # so consumers remain testable while pinned releases are migrated.
            "wind_speed_10m_max": [4.0 for _ in range(n)],
            "wind_speed_10m_mean": [3.0 for _ in range(n)],
            "dew_point_2m_mean": [12.0 for _ in range(n)],
            "relative_humidity_2m_mean": [70.0 for _ in range(n)],
        })
        df["YEAR"] = df["time"].dt.year
        df["MM"] = df["time"].dt.month
        df["DOY"] = df["time"].dt.day_of_year
        df["DATE"] = df["YEAR"].astype(str) + df["DOY"].astype(str).str.zfill(3)
        return df
    return _fake_fetch


def test_wth_writer_synthetic():
    import cropmodel_data.weather_openmeteo as om
    om._fetch_open_meteo = _make_fake_fetch()

    with tempfile.TemporaryDirectory() as work:
        log = os.path.join(work, "errors.log")
        om._process_single_point(dict(
            latitude=52.0, longitude=5.0, point_id="EU_TEST",
            output_dir=work, start_date="2010-01-01", end_date="2011-12-31",
            log_file=log,
        ))
        out = os.path.join(work, "EU_TEST.WTH")
        assert os.path.exists(out), "EU_TEST.WTH not written"

        lines = [ln.rstrip("\n") for ln in open(out) if ln.strip()]
        assert lines[0].startswith("$WEATHER"), "title line missing"
        assert lines[1].lstrip().startswith("@ INSI"), "INSI header missing"
        assert lines[3].lstrip().startswith("@  DATE"), "DATE column header missing"

        data = lines[4:]
        assert len(data) == 730, f"expected 730 daily rows, got {len(data)}"
        assert data[0][:7].strip() == "2010001", \
            f"first DATE token wrong: {data[0][:7].strip()!r}"
        assert "nan" not in "".join(data).lower(), "NaN found in data block"


# ---------------------------------------------------------------------------
# Standalone script mode
# ---------------------------------------------------------------------------

def _run_standalone():
    _fail = 0

    def check(cond, msg):
        nonlocal _fail
        if cond:
            print(f"  [ok] {msg}")
        else:
            print(f"  [FAIL] {msg}")
            _fail += 1

    print("[1/3] config_loader fallback semantics...")
    from config_loader import cfg_get
    check(cfg_get("__definitely_missing__", "DEF") == "DEF", "missing key -> default")
    ws = cfg_get("weather_source", "DAYMET")
    check(isinstance(ws, str) and ws, "weather_source resolves to a non-empty string")

    print("\n[2/3] helper module imports...")
    for mod in ["weather_daymet", "weather_nasapower", "weather_gridmet",
                "weather_openmeteo"]:
        try:
            __import__(mod)
            check(True, f"import {mod}")
        except ModuleNotFoundError as exc:
            print(f"  [skip] import {mod}: optional dep missing ({exc.name})")
        except Exception as exc:
            check(False, f"import {mod}: {exc}")

    print("\n[3/3] Open-Meteo .WTH writer (synthetic, no network)...")
    import cropmodel_data.weather_openmeteo as om
    om._fetch_open_meteo = _make_fake_fetch()

    with tempfile.TemporaryDirectory() as work:
        log = os.path.join(work, "errors.log")
        om._process_single_point(dict(
            latitude=52.0, longitude=5.0, point_id="EU_TEST",
            output_dir=work, start_date="2010-01-01", end_date="2011-12-31",
            log_file=log,
        ))
        out = os.path.join(work, "EU_TEST.WTH")
        check(os.path.exists(out), "EU_TEST.WTH written")
        if os.path.exists(out):
            lines = [ln.rstrip("\n") for ln in open(out) if ln.strip()]
            check(lines[0].startswith("$WEATHER"), "title line present")
            check(lines[1].lstrip().startswith("@ INSI"), "INSI header present")
            check(lines[3].lstrip().startswith("@  DATE"), "DATE column header present")
            data = lines[4:]
            check(len(data) == 730, f"730 daily rows (got {len(data)})")
            check(data[0][:7].strip() == "2010001", f"first DATE token = {data[0][:7].strip()}")
            check("nan" not in "".join(data).lower(), "no NaN in data block")

    print("\n=== RESULT ===")
    if _fail == 0:
        print("ALL SMOKE CHECKS PASSED.")
        sys.exit(0)
    else:
        print(f"{_fail} CHECK(S) FAILED.")
        sys.exit(1)


if __name__ == "__main__":
    _run_standalone()
