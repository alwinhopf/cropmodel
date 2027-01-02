"""Transport outages must not silently replace requested CHIRPS rain with POWER."""
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from cropmodel_data import weather_chirps_v3 as chirps


def monthly_file(tmp_path, values=(11., 22., 33.), dates=None):
    path = tmp_path / "month.nc"
    times = pd.to_datetime(dates) if dates else pd.date_range("2010-03-01", periods=len(values))
    xr.Dataset({"precip": (("time", "latitude", "longitude"),
                            np.array(values).reshape(-1, 1, 1))},
               coords={"time": times, "latitude": [0.], "longitude": [30.]}).to_netcdf(path)
    return str(path)


def failed_series():
    series = pd.Series([1., np.nan, np.nan], index=["2010060", "2010061", "2010062"])
    series.attrs.update(fetch_failures=1, failed_dates=["2010061"])
    return series


def test_failed_reads_recover_but_success_and_nodata_are_preserved(tmp_path, monkeypatch):
    path = monthly_file(tmp_path)
    downloads = []
    monkeypatch.setattr(chirps, "_cog_dates_for_year", lambda *a: [date(2010, 3, d) for d in (1, 2, 3)])
    def fetch(url, *args):
        if ".03.02." in url:
            raise OSError("HTTP 429 Too Many Requests")
        return np.array([1. if ".03.01." in url else np.nan])
    monkeypatch.setattr(chirps, "_fetch_cog_day", fetch)
    def download(*args):
        downloads.append(args)
        return path
    monkeypatch.setattr(chirps, "_download_chirps_v3_file", download)
    args = (["P"], [0.], [30.], 2010, 2010, "sat", "final", str(tmp_path))
    result = chirps._extract_chirps_v3_rain_remote_cog(*args, months=[3])
    assert result["P"].to_dict() == {"2010060": 1., "2010061": 22.}
    assert downloads == [(2010, 3, str(tmp_path), "sat", "final", "monthly_netcdf", "p05")]
    cache = pd.read_csv(next(tmp_path.glob("cog_cache*.csv")))
    assert cache.DATE.tolist() == [2010060, 2010061, 2010062]
    assert np.isnan(cache.RAIN.iloc[2])
    monkeypatch.setattr(chirps, "_extract_cog_days", lambda *a: pytest.fail("valid cache not reused"))
    assert chirps._extract_chirps_v3_rain_remote_cog(*args, months=[3])["P"].equals(result["P"])
    assert len(downloads) == 1


@pytest.mark.parametrize("kind", ["unavailable", "missing_date", "duplicate_date", "negative", "infinite"])
def test_failed_recovery_cannot_publish_cache_or_hybrid_weather(tmp_path, monkeypatch, kind):
    if kind == "unavailable":
        path = None
    elif kind == "missing_date":
        path = monthly_file(tmp_path, values=[1.])
    elif kind == "duplicate_date":
        path = monthly_file(tmp_path, values=[1., 2.], dates=["2010-03-02", "2010-03-02"])
    else:
        path = monthly_file(tmp_path, values=[1., -1. if kind == "negative" else np.inf, 3.])
    monkeypatch.setattr(chirps, "_extract_cog_days", lambda *a: {"P": failed_series()})
    monkeypatch.setattr(chirps, "_download_chirps_v3_file", lambda *a: path)
    monkeypatch.setattr(chirps, "_fetch_nasa_power", lambda *a: pytest.fail("must not silently use POWER"))
    with pytest.raises((RuntimeError, ValueError), match="CHIRPS"):
        chirps.process_weather_nasapower_chirps_v3(
            pd.DataFrame({"ID": ["P"], "LAT": [0.], "LONG": [30.]}),
            2010, 2010, str(tmp_path / "weather"), "ID", "LAT", "LONG", 1,
            str(tmp_path / "errors.log"), str(tmp_path),
            chirps_fetch_mode="remote_cog", chirps_months=[3])
    assert not list(tmp_path.glob("cog_cache*.csv"))
    assert not list(tmp_path.rglob("*.WTH"))


def test_monthly_nodata_resolves_transport_failure(tmp_path, monkeypatch):
    path = monthly_file(tmp_path, values=[1., -9999., 3.])
    monkeypatch.setattr(chirps, "_download_chirps_v3_file", lambda *a: path)
    result = chirps._recover_cog_failures(failed_series(), "P", 0., 30., 2010, "rnl", "final", str(tmp_path))
    assert result.attrs["fetch_failures"] == 0
    assert np.isnan(result.loc["2010061"])


def test_successful_nodata_does_not_download_month(tmp_path, monkeypatch):
    monkeypatch.setattr(chirps, "_download_chirps_v3_file", lambda *a: pytest.fail("nodata is not a fetch failure"))
    series = pd.Series([np.nan], index=["2010060"])
    assert chirps._recover_cog_failures(series, "P", 0., 30., 2010, "rnl", "final", str(tmp_path)).equals(series)


def test_future_dates_are_not_treated_as_transport_failures():
    safe_end = date.today() - timedelta(days=2)
    assert chirps._cog_dates_for_year(safe_end.year, None)[-1] == safe_end
    assert chirps._cog_dates_for_year(date.today().year + 1, None) == []
