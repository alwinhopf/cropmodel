"""Shared TAV/AMP definition used by every DSSAT weather writer."""
import numpy as np
import pandas as pd
import pytest

from cropmodel_data.weather_format import dssat_station_fields, format_wth_station, tav_amp


def _seasonal(start, end):
    dates = pd.date_range(start, end, freq="D")
    tavg = 10 + 10 * np.sin(2 * np.pi * (dates.day_of_year.to_numpy() - 105) / 365.25)
    return dates, tavg


def test_partial_years_do_not_bias_amp_low():
    dates, tavg = _seasonal("2019-12-01", "2021-01-31")   # partial Dec 2019 and Jan 2021
    tav, amp = tav_amp(dates.year, dates.month, tavg)
    full = (dates.year == 2020)
    ref_tav, ref_amp = tav_amp(dates.year[full], dates.month[full], tavg[full])
    assert amp == pytest.approx(ref_amp)
    assert tav == pytest.approx(ref_tav)
    assert amp > 18  # the old per-year mean including stub years gave ~6.6


def test_climatology_fallback_without_complete_year():
    dates, tavg = _seasonal("2020-07-01", "2021-06-30")
    tav, amp = tav_amp(dates.year, dates.month, tavg)
    assert amp > 18 and abs(tav - 10) < 1


def test_no_valid_temperature_gives_missing_station_values():
    tav, amp = tav_amp([2020], [1], [np.nan])
    assert np.isnan(tav) and np.isnan(amp)
    header, line = format_wth_station("TEST", 40.0, -90.0, None, tav, amp).splitlines()
    fields = dssat_station_fields(header, line)
    assert fields["TAV"] == -99 and fields["AMP"] == -99
