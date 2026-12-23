"""Regression tests for the engine, grid-point and fixed-width writer fixes."""
import warnings

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point, box

from cropmodel_runtime import engine, genotype


def _daily_rows(year, width=7):
    days = 366 if engine._is_leap(year) else 365
    return [f"{year}{doy:03d}".rjust(width) + f"{20.0:6.1f}{30.0:6.1f}{15.0:6.1f}{0.0:6.1f}"
            for doy in range(1, days + 1)]


def test_missing_weather_values_keep_their_column_width(tmp_path):
    rows = _daily_rows(2001)
    rows[9] = "2001010" + f"{20.0:6.1f}{-99.0:6.1f}{15.0:6.1f}{0.0:6.1f}"
    wth = tmp_path / "A.WTH"
    wth.write_text("@  DATE  SRAD  TMAX  TMIN  RAIN\n" + "\n".join(rows) + "\n")
    assert engine.extend_weather_repeat_single_ignore_partial(str(wth), 2001, 2001, 2002, verbose=False)
    out = wth.read_text().splitlines()[1:]
    assert {len(line) for line in out} == {len(rows[0])}
    assert out[9] == "2001010  20.0   -99  15.0   0.0"
    assert engine._format_wth_row(2001010, [20.0, -99.0, 15.0], "YYYYDDD") == "2001010  20.0   -99  15.0"


def test_numeric_station_code_is_not_a_weather_day(tmp_path):
    wth = tmp_path / "1234.WTH"
    header = ["*WEATHER DATA : 1234", "", "@ INSI      LAT     LONG  ELEV", "  1234   45.000  -90.000   100"]
    wth.write_text("\n".join(header + ["@  DATE  SRAD  TMAX  TMIN  RAIN"] + _daily_rows(2001)) + "\n")
    lines, frame = engine._read_wth_file(str(wth))
    assert len(frame) == 365
    assert lines[3] == header[3]


def test_missing_dssat_executable_reports_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.delenv("DSSAT_EXE", raising=False)
    with pytest.raises(FileNotFoundError, match="DSSAT executable not found"):
        engine.run_dssat(str(tmp_path), "no_such_dssat_binary")


def test_ids_that_differ_only_in_padding_stay_distinct(tmp_path):
    points = gpd.GeoDataFrame({"ID": ["1", "01", "2"]},
                              geometry=[Point(-90, 45), Point(-91, 45), Point(-92, 45)], crs="EPSG:4326")
    source = tmp_path / "in.gpkg"
    points.to_file(source)
    out = engine.load_existing_points(str(source), str(tmp_path / "out.shp"))
    assert out["ID"].is_unique
    assert out["ID"].str.fullmatch(r"\d{8}").all()


def test_create_grid_points_accepts_a_bare_filename(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    area = gpd.GeoDataFrame(geometry=[box(-90.1, 45.0, -90.0, 45.1)], crs="EPSG:4326")
    assert len(engine.create_grid_points(area, 5000, "grid.shp"))
    assert (tmp_path / "grid.shp").exists()


@pytest.mark.parametrize("line,value,expected", [
    ("    12  LABEL", 12.5, "  12.5  LABEL"),
    ("   5.4  LABEL", 5.0, "   5.0  LABEL"),
    ("   5.4  LABEL", 5.45, "  5.45  LABEL"),
    ("   1.2  LABEL", 1.25, "  1.25  LABEL"),
    ("   12.  LABEL", 15.0, "   15.  LABEL"),
    ("   .02  LABEL", 0.025, "  .025  LABEL"),
])
def test_species_values_grow_into_blanks_instead_of_rounding(tmp_path, line, value, expected):
    spe = tmp_path / "X.SPE"
    spe.write_text(line + "\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        genotype.edit_species(spe, {"LABEL": value})
    assert spe.read_text().splitlines() == [expected]


def test_species_rounding_that_cannot_be_avoided_warns(tmp_path):
    spe = tmp_path / "X.SPE"
    spe.write_text("  1.0 1.2  LABEL\n")
    with pytest.warns(RuntimeWarning, match="rounded"):
        genotype.edit_species(spe, {"LABEL": {"index": 1, "value": 1.25}})
    assert len(spe.read_text().splitlines()[0]) == len("  1.0 1.2  LABEL")


def test_non_utf8_names_survive_a_cultivar_edit(tmp_path):
    cul = tmp_path / "X.CUL"
    header = b"@VAR#  VRNAME.......... EXPNO   ECO#  CSDL PPSEN"
    row = b"IB0001 Caf\xe9 \x85 v1".ljust(30) + b"SB0001" + b" 12.33" + b" 0.320"
    cul.write_bytes(b"! M\xfcller\n" + header + b"\n" + row + b"\n")
    genotype.edit_cultivar(cul, "IB0001", {"PPSEN": 0.45})
    lines = cul.read_bytes().replace(b"\r\n", b"\n").split(b"\n")
    assert lines[0] == b"! M\xfcller"
    assert lines[2].startswith(row[:42])
    assert len(lines[2]) == len(row)
    assert genotype.read_cultivar_values(cul, "IB0001") == pytest.approx({"CSDL": 12.33, "PPSEN": 0.45})
