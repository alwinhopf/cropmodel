"""Shared provider edge cases, using real tiny rasters/NetCDF and native writers."""
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from cropmodel_data import soil_raster_common as soil
from cropmodel_data import weather_gridded_common as weather


def weather_frame():
    return pd.read_csv(Path(__file__).parent / "fixtures/provider_edge_weather.csv", dtype=str)


@pytest.mark.parametrize("provider", ["common", "dwd", "cmfd", "xavier"])
def test_character_weather_is_numeric_before_validation_and_publication(tmp_path, provider):
    from cropmodel_data.weather_validation import is_wth_valid
    frame = weather_frame()
    if provider == "common":
        weather.write_wth(frame, "P", 40, -90, str(tmp_path), "test", "TEST")
    else:
        from importlib import import_module
        module = import_module(f"cropmodel_data.weather_{provider}")
        extra = {"elev": 100} if provider == "dwd" else {}
        module._write_wth(frame, "P", 40, -90, output_dir=str(tmp_path), **extra)
    assert is_wth_valid(tmp_path / "P.WTH", required_columns=["TMAX", "TMIN", "RAIN", "SRAD"])
    assert frame.TMAX.iloc[0] == "10"  # no mutation of caller data
    assert (tmp_path / "P.WTH").read_text().splitlines()[4].split()[5] == "-99"


@pytest.mark.parametrize("field,value", [("TMIN", "20"), ("RAIN", "-1"), ("SRAD", "-999"), ("TMAX", "Inf")])
def test_character_invalid_weather_cannot_replace_existing_file(tmp_path, field, value):
    frame = weather_frame()
    frame.loc[0, field] = value
    target = tmp_path / "P.WTH"
    target.write_text("previous")
    with pytest.raises(ValueError):
        weather.write_wth(frame, "P", 40, -90, str(tmp_path), "test", "TEST")
    assert target.read_text() == "previous"


def test_missing_humidity_does_not_become_observed_dewpoint():
    got = weather.tdew_from_rh([20] * 5, [-999, -99, np.nan, 150, 50])
    assert np.isnan(got[:4]).all()
    assert got[4] == pytest.approx(9.2611066)


@pytest.mark.parametrize("kind,units", [("temp", "K"), ("rain", "m"), ("srad", "W/m2"), ("rh", "fraction"), ("wind", "km/h")])
def test_missing_markers_are_removed_before_unit_conversion(kind, units):
    values = weather.convert_units([-99, -999, -9999, np.inf], units, kind, wind_height_m=2)
    assert np.isnan(values).all()


def test_nasa_character_missing_values_are_normalized(monkeypatch):
    import cropmodel_data.weather_nasapower as nasa
    from types import SimpleNamespace
    data = {p: {"20200101": "-999", "20200102": "2"} for p in nasa._NASA_PARAMS}
    response = SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"properties": {"parameter": data}})
    monkeypatch.setattr(nasa.requests, "get", lambda *a, **k: response)
    got = nasa._fetch_nasa_power(40, -90, "20200101", "20200102", retries=1)
    assert (got[nasa._NASA_PARAMS].iloc[0] == -99).all()
    assert (got[nasa._NASA_PARAMS].iloc[1] == 2).all()


def test_soil_property_and_depth_tokens_do_not_collide(tmp_path):
    for name in ["ksat_0_5.tif", "sand_60_100.tif", "sat_0_50.tif"]:
        (tmp_path / name).touch()
    assert soil.find_raster(str(tmp_path), ["sat"], "0_5") is None
    assert soil.find_raster(str(tmp_path), ["sand"], "0_10") is None
    correct = tmp_path / "sat_0-5cm.tif"
    correct.touch()
    assert soil.find_raster(str(tmp_path), ["sat"], "0_5") == str(correct)
    (tmp_path / "sat_0_5.tif").touch()
    with pytest.raises(ValueError, match="Ambiguous"):
        soil.find_raster(str(tmp_path), ["sat"], "0_5")


def test_soil_raster_outside_mask_and_scale(tmp_path):
    rasterio = pytest.importorskip("rasterio")
    path = tmp_path / "soil.tif"
    with rasterio.open(path, "w", driver="GTiff", width=2, height=1, count=1,
                       dtype="float32", crs="EPSG:4326",
                       transform=rasterio.transform.from_origin(-91, 41, 1, 2)) as dst:
        dst.write(np.array([[10, 20]], dtype="float32"), 1)
        dst.write_mask(np.array([[255, 0]], dtype="uint8"))
        dst.scales = (.1,)
        dst.offsets = (.5,)
    values = soil.sample_raster(str(path), [40, 40, 40], [-90.5, -89.5, -85])
    np.testing.assert_allclose(values, [1.5, np.nan, np.nan], equal_nan=True)


@pytest.mark.parametrize("provider", ["common", "xavier"])
def test_netcdf_dimension_order_when_points_equal_days(tmp_path, provider):
    xr = pytest.importorskip("xarray")
    path = tmp_path / "tmax.nc"
    ds = xr.Dataset({"tmax": (("lat", "lon", "time"), np.array([[[10., 11.]], [[20., 21.]]]), {"units": "degC"})},
                    coords={"lat": [40., 41.], "lon": [-90.], "time": pd.date_range("2020-01-01", periods=2)})
    ds.to_netcdf(path)
    if provider == "common":
        got = weather.extract_netcdf_series(path, ["tmax"], ["A", "B"], [40., 41.], [-90., -90.], 2020, 2020, "temp")
    else:
        from cropmodel_data.weather_xavier import _extract_points
        got = _extract_points([path], "TMAX", ["A", "B"], [40., 41.], [-90., -90.], 2020, 2020)
    assert got == {"A": {"2020001": 10., "2020002": 11.}, "B": {"2020001": 20., "2020002": 21.}}


@pytest.mark.parametrize("token,value,column,expected", [("temp", 293.15, "TMAX", 20), ("prec", 1., "RAIN", 24), ("srad", 100., "SRAD", 8.64)])
def test_cmfd_requires_all_eight_three_hourly_observations(tmp_path, token, value, column, expected):
    xr = pytest.importorskip("xarray")
    from cropmodel_data.weather_cmfd import _extract_daily
    path = tmp_path / (token + ".nc")
    times = pd.date_range("2020-01-01", periods=16, freq="3h")
    values = np.full((2, 1, 16), value)
    values[1, 0, 0] = -999  # undeclared sentinel must not become real forcing
    ds = xr.Dataset({token: (("lat", "lon", "time"), values)},
                    coords={"lat": [40., 41.], "lon": [-90.], "time": times})
    ds = ds.isel(time=list(range(15)))  # final day lacks the last interval
    ds.to_netcdf(path)
    got = _extract_daily([path], token, ["A", "B"], [40., 41.], [-90., -90.])
    assert got["A"][column].iloc[0] == pytest.approx(expected)
    assert np.isnan(got["A"][column].iloc[1])
    assert got["B"][column].isna().all()
    with pytest.raises(ValueError, match="Duplicate"):
        _extract_daily([path, path], token, ["A"], [40.], [-90.])
    with pytest.raises(ValueError, match="outside grid"):
        _extract_daily([path], token, ["A"], [45.], [-90.])


@pytest.mark.parametrize("provider", ["openlandmap", "hihydrosoil"])
def test_incomplete_soil_profiles_never_get_mapping_entries(tmp_path, monkeypatch, provider):
    from importlib import import_module
    module = import_module("cropmodel_data.soil_" + provider)
    calls = 0
    if provider == "openlandmap":
        monkeypatch.setattr(module, "_resolve_assets", lambda c: [(15, c)])
        def sample(*args):
            nonlocal calls
            value = [20, 40, 40, 140, 4][calls % 5]
            calls += 1
            return np.array([np.nan if calls == 6 else value, value])
        monkeypatch.setattr(module, "_sample_cog", sample)
        prefix = []
        expected_depths = [30, 60, 100]
    else:
        monkeypatch.setattr(module, "find_raster", lambda root, tokens, depth: tokens[0])
        def sample(path, *args):
            nonlocal calls
            calls += 1
            value = {"pf42": .1, "pf25": .25, "thetas": .45, "ksat": 24, "organic": 1.724,
                     "texture": 1, "sand": 40, "clay": 20, "silt": 40}[path]
            return np.array([np.nan if calls == 10 else value, value])
        monkeypatch.setattr(module, "sample_raster", sample)
        prefix = [str(tmp_path)]
        expected_depths = [5, 15, 30, 60, 100, 200]
    points = pd.DataFrame({"ID": ["BAD", "GOOD"], "LAT": 40., "LONG": -90.})
    mapping = tmp_path / "map.csv"
    dest = tmp_path / "sol"
    getattr(module, "process_soils_" + provider)(points, *prefix, str(mapping), str(dest))
    assert pd.read_csv(mapping).ID.tolist() == ["GOOD"]
    assert not (dest / "BAD.SOL").exists()
    from cropmodel_data.soil_validation import soil_file_issue
    assert soil_file_issue(dest / "GOOD.SOL") is None
    lines = (dest / "GOOD.SOL").read_text().splitlines()
    depths = [int(line[:6]) for line in lines if line[:6].strip().isdigit()]
    assert depths == expected_depths


def soil_frame():
    return pd.DataFrame(dict(ID=["P", "P"], latitude=40., longitude=-90., depth_bottom=[15, 30],
                             depth_center=[7.5, 22.5], sand=40., clay=20., silt=40., bdod=1.4,
                             soc_pct=2., cfvo=0., SLLL=.15, SDUL=.30, SSAT=.5))


@pytest.mark.parametrize("depths", [[15, 15], [0, 30], [15.5, 30], [15, np.inf]])
def test_common_soil_writer_rejects_bad_depths_before_replacing(tmp_path, depths):
    from cropmodel_data.soil_soilgrids_online import _format_dssat_sol_file
    frame = soil_frame()
    frame["depth_bottom"] = depths
    target = tmp_path / "P.SOL"
    target.write_text("previous")
    with pytest.raises(ValueError, match="depth"):
        _format_dssat_sol_file(frame, str(tmp_path))
    assert target.read_text() == "previous"


def test_common_soil_writer_accepts_character_properties(tmp_path):
    from cropmodel_data.soil_soilgrids_online import _format_dssat_sol_file
    from cropmodel_data.soil_validation import soil_file_issue
    _format_dssat_sol_file(soil_frame().astype(str), str(tmp_path))
    assert soil_file_issue(tmp_path / "P.SOL") is None


def test_serialized_soil_hydraulic_rounding_cannot_destroy_prior_file(tmp_path):
    from cropmodel_data.soil_soilgrids_online import _format_dssat_sol_file
    frame = soil_frame()
    frame["SDUL"] = .1501
    target = tmp_path / "P.SOL"
    target.write_text("previous")
    with pytest.raises(ValueError, match="hydraulic"):
        _format_dssat_sol_file(frame, str(tmp_path))
    assert target.read_text() == "previous"
