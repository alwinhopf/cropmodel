"""Regression tests for the December 2026 review: provider delay, GridMET, SoilGrids.

Offline; ``testthat/test_review_fixes.R`` asserts the same behaviour in R.
"""
import os
import threading
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from cropmodel_data import soil_soilgrids_online as soilgrids
from cropmodel_data import weather_gridmet, weather_gridded_common as common


def _daily(last, n=10):
    days = pd.date_range(end=last, periods=n)
    return pd.DataFrame({"DATE": days.strftime("%Y%j"), "TMAX": 30.0, "TMIN": 15.0, "RAIN": 0.0, "SRAD": 20.0})


def test_unpublished_recent_days_are_dropped():
    today = date.today()
    df = _daily(today)
    df.loc[7:, "SRAD"] = -999.0
    df.loc[2, "SRAD"] = np.nan                       # an inner gap stays for validation to reject
    out, last = common.trim_latency_days(df, today)
    assert len(out) == 7 and np.isnan(out.loc[2, "SRAD"])
    assert last.date() == today - timedelta(days=3)


def test_old_gaps_are_never_dropped():
    old = date.today() - timedelta(days=200)
    df = _daily(old)
    df.loc[9, "SRAD"] = np.nan
    out, last = common.trim_latency_days(df, old)
    assert len(out) == 10 and last.date() == old


def _wth(path, first, n):
    rows = [f"{day:%Y%j}{20.0:6.1f}{30.0:6.1f}{15.0:6.1f}{0.0:6.1f}{12.0:6.1f}{70.0:6.1f}{200.0:6.1f}" for day in pd.date_range(first, periods=n)]
    path.write_text("\n".join(["*WEATHER DATA : X", "", "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT",
                               "  XXXX   40.000  -90.000   100  22.0  10.0   2.0   2.0",
                               "@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"] + rows) + "\n")
    return str(path)


def test_only_files_that_end_early_are_refreshed(tmp_path):
    start = pd.Timestamp("2020-01-01")
    end = start + pd.Timedelta(days=9)
    assert not common.weather_file_current(str(tmp_path / "none.WTH"), start, end)
    assert common.weather_file_current(_wth(tmp_path / "full.WTH", start, 10), start, end)
    assert not common.weather_file_current(_wth(tmp_path / "short.WTH", start, 5), start, end)
    # A layout we do not recognise may be the user's own file: keep it.
    (tmp_path / "own.WTH").write_text("my notes")
    assert common.weather_file_current(str(tmp_path / "own.WTH"), start, end)


def test_files_cut_short_by_provider_delay_are_reused_the_same_day(tmp_path):
    end = pd.Timestamp(date.today())
    start = end - pd.Timedelta(days=9)
    path = _wth(tmp_path / "recent.WTH", start, 7)
    assert common.weather_file_current(path, start, end)
    stamp = os.stat(path).st_mtime - 2 * 86400
    os.utime(path, (stamp, stamp))
    assert not common.weather_file_current(path, start, end)


def test_gridmet_address_is_configurable(monkeypatch):
    assert weather_gridmet._gridmet_url("tmmn", 2020) == (
        "https://thredds.northwestknowledge.net/thredds/fileServer/MET/tmmn/tmmn_2020.nc")
    monkeypatch.setattr(weather_gridmet, "get_config_value", lambda key, default: "file:///m/{variable}-{year}.nc")
    assert weather_gridmet._gridmet_url("pr", 1999) == "file:///m/pr-1999.nc"


def test_soilgrids_read_has_one_overall_deadline(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(soilgrids, "get_config_number", lambda key, default: 0.2)
    monkeypatch.setattr(soilgrids, "_read_soilgrids_vrt_layer_direct", lambda *args: release.wait(30))
    try:
        with pytest.raises(soilgrids.SoilGridsDeadlineError, match="vrt_timeout_seconds"):
            soilgrids._read_soilgrids_vrt_layer("/vsicurl/https://example.invalid/x.vrt", [0.0], [0.0])
    finally:
        release.set()


def test_soilgrids_read_passes_values_and_errors_through(monkeypatch):
    def direct(url, lons, lats, limit=300):
        if "bad" in url:
            raise OSError("broken layer")
        return np.array(lons)

    monkeypatch.setattr(soilgrids, "_read_soilgrids_vrt_layer_direct", direct)
    assert soilgrids._read_soilgrids_vrt_layer("/vsicurl/https://example.invalid/x", [1.5], [0]).tolist() == [1.5]
    with pytest.raises(OSError, match="broken layer"):
        soilgrids._read_soilgrids_vrt_layer("/vsicurl/https://example.invalid/bad", [1.5], [0])
