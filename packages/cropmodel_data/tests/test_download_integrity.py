"""Downloads are shared and resumed, and an outage is never mistaken for missing data."""
import datetime as dt
import os
import sys
import types
import zipfile
from contextlib import nullcontext
from email.utils import formatdate

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import requests

from cropmodel_data import (soil_gnatsgo, soil_isdasoil, soil_polaris, soil_raster_common,
                            soil_soilgrids_online, weather_agera5, weather_cmfd, weather_era5land, weather_eobs,
                            weather_gridded_common,
                            weather_nasapower, weather_nasapower_chirps, weather_openmeteo, weather_prism)
from cropmodel_data.provider_cache import ProviderFileMissing, download_file, period_file, refreshed_file
from cropmodel_data.provider_retry import ProviderConnectivityError
from cropmodel_data.spatial_fallback import provider_outcomes


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)


NO_WAIT = dict(sleep=lambda seconds: None)    # a default argument keeps the real time.sleep


def points(ids, lats, lons):
    return gpd.GeoDataFrame({"ID": ids, "LAT": lats, "LONG": lons},
                            geometry=gpd.points_from_xy(lons, lats), crs=4326)


def outcomes(folder):
    return {pid: outcome["status"] for pid, outcome in provider_outcomes(folder).items()}


class Reply:
    """A requests response: status, body and headers."""

    def __init__(self, status=200, body=b"", headers=None, data=None):
        self.status_code, self.content, self.data = status, body, data
        self.headers = {"Content-Length": str(len(body)), **(headers or {})}
        self.text = body.decode(errors="replace")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def json(self):
        return self.data

    def iter_content(self, chunk_size):
        yield self.content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


def serve(monkeypatch, *replies):
    """Answer each requests.get with the next reply; the last one repeats. Returns the calls."""
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        reply = replies[min(len(calls), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(requests, "get", get)
    return calls


# ---------------------------------------------------------------- shared helpers

def test_incomplete_download_is_repeated_and_never_replaces_the_cached_file(monkeypatch, tmp_path):
    dest = tmp_path / "year.nc"
    dest.write_bytes(b"old")
    short = Reply(body=b"ne", headers={"Content-Length": "3"})
    calls = serve(monkeypatch, short, Reply(503), Reply(body=b"new"))
    assert download_file("http://x/year.nc", str(dest), **NO_WAIT)
    assert dest.read_bytes() == b"new" and len(calls) == 3
    serve(monkeypatch, short)
    with pytest.raises(ProviderConnectivityError):
        download_file("http://x/year.nc", str(dest), **NO_WAIT)
    assert dest.read_bytes() == b"new" and os.listdir(tmp_path) == ["year.nc"]


def test_missing_file_is_not_an_outage(monkeypatch, tmp_path):
    calls = serve(monkeypatch, Reply(404))
    with pytest.raises(ProviderFileMissing):
        download_file("http://x/none.nc", str(tmp_path / "none.nc"))
    assert len(calls) == 1


def test_yearly_file_is_refreshed_until_it_covers_the_period(monkeypatch, tmp_path):
    dest, today = tmp_path / "2026.txt", dt.date.today()

    def last_day(path):
        return dt.date.fromisoformat(open(path).read())

    def cached(day, checked_days_ago):
        dest.write_text(str(day))
        stamp = dt.datetime.now().timestamp() - 86400 * checked_days_ago
        os.utime(dest, (stamp, stamp))

    start, newer = today - dt.timedelta(300), today - dt.timedelta(5)
    fetch = lambda: period_file(["http://x/f"], str(dest), last_day, start, today, **NO_WAIT)
    cached(today - dt.timedelta(40), 3)
    calls = serve(monkeypatch, Reply(body=str(newer).encode(), headers={"Last-Modified": formatdate()}))
    fetch(); fetch()                                     # the second run finds it checked today
    assert last_day(dest) == newer and len(calls) == 1
    cached(newer, 3)
    serve(monkeypatch, requests.ConnectionError("Connection refused"))
    assert fetch() == str(dest)                          # recent enough to go on
    cached(today - dt.timedelta(200), 3)
    with pytest.raises(ProviderConnectivityError):       # old data must not pass as current
        fetch()
    dest.unlink()
    serve(monkeypatch, Reply(404))
    assert period_file(["http://x/f"], str(dest), last_day, newer, today, **NO_WAIT) is None    # not published yet
    with pytest.raises(ProviderFileMissing):
        period_file(["http://x/f"], str(dest), last_day, start, today, **NO_WAIT)


def test_station_list_stays_usable_during_an_outage(monkeypatch, tmp_path):
    dest = tmp_path / "stations.txt"
    dest.write_text("list")
    os.utime(dest, (0, 0))
    serve(monkeypatch, requests.ConnectionError("Connection refused"))
    assert refreshed_file("http://x/s", str(dest), lambda path: True, **NO_WAIT) == str(dest)
    with pytest.raises(ProviderConnectivityError):
        refreshed_file("http://x/t", str(tmp_path / "other.txt"), lambda path: True, **NO_WAIT)


# ---------------------------------------------------------------- weather

def test_nasa_power_asks_once_per_grid_cell(monkeypatch, tmp_path):
    days = [day.strftime("%Y%m%d") for day in pd.date_range("2020-01-01", "2020-12-31")]
    values = dict(ALLSKY_SFC_SW_DWN=15, T2M_MAX=20, T2M_MIN=10, T2M=15, PRECTOTCORR=1, T2MDEW=8, RH2M=60, WS2M=2)
    reply = Reply(data={"properties": {"parameter": {
        name: dict.fromkeys(days, values.get(name, 1)) for name in weather_nasapower._NASA_PARAMS}}})
    calls = serve(monkeypatch, reply)
    grid = points(["A", "B", "C"], [42.01, 42.2, 42.6], [-93.5, -93.6, -93.5])    # A and B share a cell
    weather_nasapower.process_weather_nasapower(grid, 2020, 2020, str(tmp_path), "ID", "LAT", "LONG", 1,
                                                str(tmp_path / "err.log"))
    assert sorted(p.name for p in tmp_path.glob("*.WTH")) == ["A.WTH", "B.WTH", "C.WTH"]
    assert len(calls) == 2


def test_chirps_v2_has_no_rain_after_2026(monkeypatch, tmp_path):
    monkeypatch.setattr(weather_gridded_common, "published_period",
                        lambda *args: (dt.date(2026, 1, 1), dt.date(2027, 6, 1)))
    calls = serve(monkeypatch, Reply(404))
    with pytest.raises(ValueError, match="CHIRPS v3"):
        weather_nasapower_chirps.process_weather_nasapower_chirps(
            points(["A"], [1.0], [36.0]), 2026, 2027, str(tmp_path / "w"), "ID", "LAT", "LONG", 1, str(tmp_path / "e.log"),
            str(tmp_path / "cache"))
    assert not calls


def test_era5_land_points_in_a_cell_share_one_request(monkeypatch, tmp_path):
    hours = pd.date_range("2020-01-01", "2020-12-31 23:00", freq="h")
    asked = []

    def download(lat, lon, start, end, target, user="x"):
        asked.append((lat, lon))
        open(target, "w").close()

    monkeypatch.setattr(weather_era5land, "_download_era5_land_point_csv", download)
    monkeypatch.setattr(weather_era5land, "_read_era5_land_hourly_csv", lambda path: pd.DataFrame({"time": hours}))
    monkeypatch.setattr(weather_era5land, "_aggregate_era5_land_to_daily", lambda *args: (pd.DataFrame(), {}, {}))
    monkeypatch.setattr(weather_era5land, "_write_dssat_weather_file",
                        lambda daily, lat, lon, path, pid: open(path, "w").close())
    grid = points(["A", "B", "C"], [42.01, 42.04, 42.16], [-93.51, -93.54, -93.5])
    weather_era5land.process_weather_era5_land(grid, 2020, 2020, str(tmp_path), "ID", "LAT", "LONG", 2,
                                               str(tmp_path / "err.log"))
    assert len(asked) == 2 and len(list(tmp_path.glob("*.WTH"))) == 3


def agera5_zip(path, last_day):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"Temperature_C3S_{last_day:%Y%m%d}_x.nc", "data")
    return str(path)


def test_agera5_resumed_run_uses_the_larger_cached_area(monkeypatch, tmp_path):
    requested = []

    class Client:
        def retrieve(self, dataset, request, target):
            requested.append(request["area"])
            agera5_zip(target, dt.date.today() - dt.timedelta(8))

    monkeypatch.setitem(sys.modules, "cdsapi", types.ModuleType("cdsapi"))
    monkeypatch.setattr(weather_agera5, "_make_cds_client", lambda module: Client())
    download = lambda year, area: weather_agera5._download_agera5_var(
        "2m_temperature", "statistic", "24_hour_maximum", year, area, str(tmp_path))
    full = download(2020, [43.2, -94.2, 40.8, -91.8])
    agera5_zip(full, dt.date(2020, 12, 31))
    assert download(2020, [42.2, -93.2, 41.8, -92.8]) == full and len(requested) == 1
    # A file of the current period is outdated once the provider has published more days.
    year = (dt.date.today() - dt.timedelta(8)).year
    current = download(year, [43.2, -94.2, 40.8, -91.8])
    agera5_zip(current, dt.date(year, 1, 1))
    os.utime(current, (0, 0))
    assert download(year, [43.2, -94.2, 40.8, -91.8]) == current and len(requested) == 3


def test_agera5_failed_variable_is_retried_later(monkeypatch, tmp_path):
    monkeypatch.setattr(weather_agera5, "_download_agera5_var", lambda *args: None)
    weather_agera5.process_weather_agera5(points(["A"], [42.0], [-93.0]), 2020, 2020, str(tmp_path), "ID", "LAT", "LONG",
                                          1, str(tmp_path / "err.log"), str(tmp_path / "cache"))
    assert outcomes(tmp_path) == {"A": "retryable"} and not list(tmp_path.glob("*.WTH"))


def test_eobs_failed_variable_stops_the_run(monkeypatch, tmp_path):
    class Client:
        def retrieve(self, *args):
            raise RuntimeError("HTTP 503 temporarily unavailable")

    monkeypatch.setitem(sys.modules, "cdsapi", types.ModuleType("cdsapi"))
    monkeypatch.setattr(weather_eobs, "make_cds_client", lambda module: Client())
    with pytest.raises(ProviderConnectivityError, match="E-OBS"):
        weather_eobs.process_weather_eobs(points(["A"], [50.0], [8.0]), 2020, 2020, str(tmp_path), "ID", "LAT", "LONG",
                                          1, str(tmp_path / "err.log"), eobs_use_cds=True)
    assert not list(tmp_path.glob("*.WTH"))


def test_open_meteo_daily_limit_stops_without_waiting(monkeypatch, tmp_path):
    calls = serve(monkeypatch, Reply(429, data={"reason": "Daily API request limit exceeded."}))
    with pytest.raises(ProviderConnectivityError, match="Daily API request limit"):
        weather_openmeteo.process_weather_openmeteo(
            points(["A", "B"], [42.0, 43.0], [-93.5, -93.5]), 2020, 2020, str(tmp_path), "ID", "LAT", "LONG", 1,
            str(tmp_path / "err.log"))
    assert len(calls) == 1


def test_prism_stops_asking_an_unreachable_service(monkeypatch, tmp_path):
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        raise requests.ConnectionError("Connection refused")

    monkeypatch.setattr(requests, "post", post)
    ids = [f"P{i}" for i in range(8)]
    weather_prism.process_weather_prism(
        points(ids, np.linspace(41, 42, 8), [-93.5] * 8), 2022, 2022, str(tmp_path / "w"), "ID", "LAT", "LONG", 1,
        str(tmp_path / "err.log"))
    assert len(calls) == 9                               # three attempts for each of three points
    assert outcomes(tmp_path / "w") == dict.fromkeys(ids, "retryable")


def test_cmfd_skips_only_the_point_outside_the_grid(tmp_path):
    import xarray as xr
    time = pd.date_range("2018-01-01", "2018-12-31 21:00", freq="3h")
    for token, value in dict(temp=290, prec=.1, srad=200, wind=2, shum=.005, pres=101325).items():
        data = np.full((len(time), 2, 2), float(value))
        if token == "temp":
            data += np.sin(np.arange(len(time)) / 4 * np.pi)[:, None, None] * 5
        xr.Dataset({token: (("time", "lat", "lon"), data)},
                   {"time": time, "lat": [35.05, 35.15], "lon": [110.05, 110.15]}).to_netcdf(
                       tmp_path / f"{token}_CMFD_2018.nc")
    weather_cmfd.process_weather_cmfd(points(["IN", "OUT"], [35.1, 10.0], [110.1, 10.0]), 2018, 2018,
                                      str(tmp_path / "w"), "ID", "LAT", "LONG", 1, str(tmp_path / "err.log"),
                                      cmfd_nc_dir=str(tmp_path))
    assert [p.name for p in (tmp_path / "w").glob("*.WTH")] == ["IN.WTH"]
    assert outcomes(tmp_path / "w") == {"OUT": "no_data"}


# ---------------------------------------------------------------- soil

def soil_layers(pid, clay=20.0):
    return pd.DataFrame(dict(ID=pid, latitude=40.0, longitude=-90.0, depth_bottom=[15, 30], depth_center=[7.5, 22.5],
                             sand=40.0, clay=clay, silt=40.0, bdod=1.4, soc_pct=2.0, cfvo=0.0))


def test_one_unusable_soil_point_does_not_stop_the_others(tmp_path):
    def publish(frames, required=("sand", "clay")):
        return soil_raster_common.publish_profiles(
            pd.concat(frames), soil_raster_common.add_physics_texture, str(tmp_path / "sol"), str(tmp_path / "map.csv"),
            "Test", "Test source", "tag", [15, 30], required)

    os.makedirs(tmp_path / "sol")
    frames = [soil_layers("GOOD"), soil_layers("GAP", [20.0, np.nan]), soil_layers("BAD", 170.0)]
    with pytest.warns(UserWarning, match="incomplete profile"):
        assert publish(frames) == ["GOOD"]
    assert pd.read_csv(tmp_path / "map.csv").ID.tolist() == ["GOOD"]
    assert outcomes(tmp_path / "sol") == {"GAP": "no_data", "BAD": "no_data"}
    with pytest.warns(UserWarning), pytest.raises(ValueError, match="no data"):
        publish(frames[1:2])


def test_unreadable_remote_raster_is_an_outage():
    with pytest.raises(ProviderConnectivityError):
        soil_raster_common.sample_remote("http://127.0.0.1:9/none.tif", [1.0], [30.0], attempts=2)


def test_isdasoil_outage_writes_no_default_soil(monkeypatch, tmp_path):
    def sample(url, lats, lons, bands):
        if "carbon_organic" in url:
            raise ProviderConnectivityError("offline")
        return np.full((len(lats), bands), 30.0)

    monkeypatch.setattr(soil_isdasoil, "sample_remote", sample)
    with pytest.raises(ProviderConnectivityError):
        soil_isdasoil.process_soils_isdasoil(points(["A"], [-0.5], [35.0]), str(tmp_path / "m.csv"),
                                             str(tmp_path / "sol"), 1, "ID", "LAT", "LONG")
    assert not list((tmp_path / "sol").glob("*.SOL"))


def test_gnatsgo_points_in_a_tile_share_one_request(monkeypatch):
    calls = []

    def cells(top, left, height, width):
        calls.append((height, width))
        return left + np.arange(width) + np.zeros((height, 1))     # the key is the column

    monkeypatch.setattr(soil_gnatsgo, "_wcs_cells", cells)
    keys = [r["mukey"] for r in soil_gnatsgo._gnatsgo_mukeys([(42.0, -93.5), (42.05, -93.45), (60.0, -150.0)])]
    assert len(calls) == 1 and keys[2] is None
    assert int(keys[1]) - int(keys[0]) in range(130, 150)          # 4.1 km of 30 m cells
    # A failed transformation says nothing about the soil.
    assert not soil_gnatsgo._gnatsgo_mukeys([(95.0, -93.5)])[0]["ok"]


def polaris_tiles(folder, tile, origin, missing=()):
    import rasterio
    from rasterio.transform import from_origin
    values = dict(clay=25, sand=40, silt=35, bd=1.35, om=.3, ph=6.4, theta_r=.06, theta_s=.46, alpha=-1.3, n=1.5, ksat=.1)
    for var, value in values.items():
        for label in soil_polaris._DEPTH_LABELS:
            if (var, label) not in missing:
                path = folder / var / "p50" / label / f"{tile}.tif"
                path.parent.mkdir(parents=True, exist_ok=True)
                with rasterio.open(path, "w", driver="GTiff", width=10, height=10, count=1, dtype="float32",
                                   crs="EPSG:4326", transform=from_origin(*origin, .1, .1)) as dst:
                    dst.write(np.full((10, 10), value, dtype="float32"), 1)


# An unreadable water-retention layer used to be replaced by an estimate from texture.
@pytest.mark.parametrize("reply, layer, status", [(Reply(503), "theta_r", "retryable"), (Reply(404), "clay", "no_data")])
def test_polaris_unreadable_layer_gives_no_profile(monkeypatch, tmp_path, reply, layer, status):
    cache = tmp_path / "cache"
    polaris_tiles(cache, "lat4142_lon-94-93", (-94, 42))
    polaris_tiles(cache, "lat3536_lon-97-96", (-97, 36), missing=[(layer, "5_15")])
    serve(monkeypatch, reply)
    with pytest.warns(UserWarning) if status == "retryable" else nullcontext():
        soil_polaris.process_soils_polaris(points(["A", "B"], [41.35, 35.4], [-93.4, -96.5]), str(tmp_path / "m.csv"),
                                           str(tmp_path / "sol"), "ID", cache_dir=str(cache))
    assert [p.name for p in (tmp_path / "sol").glob("*.SOL")] == ["A.SOL"]
    assert outcomes(tmp_path / "sol") == {"B": status}


def test_polaris_outage_stops_after_three_tiles(monkeypatch, tmp_path):
    tiles = []

    def read_tile(tile, *args):
        tiles.append(tile)
        raise ProviderConnectivityError("connection refused")
        yield

    monkeypatch.setattr(soil_polaris, "_read_tile", read_tile)
    ids = list("ABCDE")
    with pytest.warns(UserWarning), pytest.raises(ProviderConnectivityError):
        soil_polaris.process_soils_polaris(points(ids, [35.5, 36.5, 37.5, 38.5, 39.5], [-96.5] * 5),
                                           str(tmp_path / "m.csv"), str(tmp_path / "sol"), "ID")
    assert len(tiles) == 3 and outcomes(tmp_path / "sol") == dict.fromkeys(ids, "retryable")


def test_soilgrids_rest_outage_differs_from_a_place_without_soil(monkeypatch, tmp_path):
    grid = points(list("ABCDE"), [42.0] * 5, [-93.0, -93.1, -93.2, -93.3, -93.4])
    run = lambda out: soil_soilgrids_online.process_soils_soilgrids_online(
        grid, str(tmp_path / "m.csv"), str(tmp_path / out), "ID", use_rest_api=True)
    calls = serve(monkeypatch, Reply(503))
    with pytest.warns(UserWarning), pytest.raises(ProviderConnectivityError):
        run("down")
    assert len(calls) == 15 and outcomes(tmp_path / "down") == dict.fromkeys("ABCDE", "retryable")
    serve(monkeypatch, Reply(data={"properties": {"layers": []}}))
    with pytest.raises(RuntimeError):
        run("sea")
    assert outcomes(tmp_path / "sea") == dict.fromkeys("ABCDE", "no_data")
