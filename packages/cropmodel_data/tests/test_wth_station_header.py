"""The .WTH station line must line up with its header the way DSSAT reads it.

DSSAT's PARSE_HEADERS (Utilities/READS.for) gives each station field the
columns that end where its header label ends, and IPWTH (Weather/IPWTH_alt.for)
reads that slice. A value printed one column to the right is read truncated:
TAV 19.7 becomes 19, a missing elevation -99 becomes -9. These tests read every
writer's station line through a port of that logic.
"""
import importlib
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from cropmodel_data.weather_format import (
    WTH_STATION_HEADER,
    dssat_station_fields,
    format_wth_station,
)

LABELS = ["INSI", "LAT", "LONG", "ELEV", "TAV", "AMP", "REFHT", "WNDHT"]
CLASSIC_HEADER = "@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT"


def assert_station_line_aligned(path, lat=None, lon=None, elev=None):
    """Every value DSSAT reads equals the value the writer printed."""
    lines = Path(path).read_text().splitlines()
    i = next(k for k, line in enumerate(lines) if re.match(r"@\s*INSI\b", line))
    header, data = lines[i], lines[i + 1]
    tokens = data.split()
    assert len(tokens) == len(LABELS), data
    read = dssat_station_fields(header, data)
    assert [k for k in read if k in LABELS] == LABELS, header
    assert read["INSI"] == tokens[0]
    for label, token in zip(LABELS[1:], tokens[1:]):
        assert read[label] == pytest.approx(float(token)), (label, header, data)
    if lat is not None:
        assert read["LAT"] == pytest.approx(lat, abs=5e-4)
    if lon is not None:
        assert read["LONG"] == pytest.approx(lon, abs=5e-4)
    if elev is not None:
        assert read["ELEV"] == pytest.approx(elev)
    return read


def _year_frame():
    dates = pd.date_range("2023-01-01", "2023-12-31", freq="D")
    doy = dates.day_of_year.to_numpy()
    tmean = 12.3 - 12.7 * np.cos(2 * np.pi * (doy - 15) / 365.0)
    return pd.DataFrame(dict(
        DATE=dates.strftime("%Y%j"), YEAR=dates.year, MM=dates.month, DOY=doy,
        SRAD=15.0, TMAX=tmean + 5.0, TMIN=tmean - 5.0, RAIN=1.0,
        TDEW=tmean - 6.0, RH2M=70.0, WIND=2.5,
    ))


def test_reader_reproduces_dssat_misreads_of_the_old_layouts():
    # The old writers printed a 9-wide longitude under a LONG label that ends
    # one column earlier, so DSSAT dropped the last digit of every later field.
    shifted = "  CMFD  45.1234    7.1234   -99  12.0  19.7   2.0  10.0"
    read = dssat_station_fields(CLASSIC_HEADER, shifted)
    assert (read["ELEV"], read["TAV"], read["AMP"]) == (-9.0, 12.0, 19.0)
    dwd = "  DWD   45.1234    7.1234   450  12.0  19.7   2.0  10.0"
    assert dssat_station_fields(CLASSIC_HEADER, dwd)["ELEV"] == 45.0
    era5 = "E5LD     45.1234    7.1234   -99  12.3  25.4   2.0  10.0"
    read = dssat_station_fields(CLASSIC_HEADER, era5)
    assert (read["TAV"], read["AMP"], read["WNDHT"]) == (9.0, 3.0, 0.0)


@pytest.mark.parametrize("lat,lon,elev,tav,amp,refht,wndht", [
    (45.1234, 7.1234, None, 12.3, 25.4, 2.0, 10.0),
    (-33.9, -100.1234, 450, -5.6, 31.2, 2.0, 2.0),
    (89.9999, -179.9999, 4321, 99.9, 0.0, None, None),
    (0.0, 180.0, float("nan"), -12.3, 9.9, 1.5, 3.0),
])
def test_shared_formatter_round_trips_through_dssat_reader(lat, lon, elev, tav, amp, refht, wndht):
    header, data = format_wth_station("TEST", lat, lon, elev, tav, amp, refht, wndht).split("\n")
    assert header == WTH_STATION_HEADER
    read = dssat_station_fields(header, data)
    expected = dict(LAT=lat, LONG=lon, TAV=tav, AMP=amp,
                    ELEV=-99 if elev is None or not math.isfinite(elev) else elev,
                    REFHT=-99 if refht is None else refht,
                    WNDHT=-99 if wndht is None else wndht)
    assert read["INSI"] == "TEST"
    for key, value in expected.items():
        assert read[key] == pytest.approx(value, abs=5e-5), key


def test_shared_formatter_refuses_values_that_would_shift_columns():
    with pytest.raises(ValueError, match="TAV"):
        format_wth_station("TEST", 0, 0, None, 1234.5, 1.0)
    with pytest.raises(ValueError, match="ELEV"):
        format_wth_station("TEST", 0, 0, 123456, 1.0, 1.0)
    with pytest.raises(ValueError, match="INSI"):
        format_wth_station("TOOLONG", 0, 0)


@pytest.mark.parametrize("provider", [
    "gridded_common", "era5land", "dwd", "cmfd", "xavier", "eobs", "agera5",
])
def test_direct_writers_station_line_matches_dssat(provider, tmp_path):
    module = importlib.import_module("cropmodel_data.weather_" + provider)
    frame = _year_frame()
    lat, lon = -33.9123, -100.1234
    elev = None
    if provider == "dwd":
        elev = 450.0
        module._write_wth(frame, "TEST", lat, lon, elev, str(tmp_path))
    elif provider == "gridded_common":
        module.write_wth(frame, "TEST", lat, lon, str(tmp_path), "test", "TEST", wndht=10.0)
    elif provider == "era5land":
        module._write_dssat_weather_file(frame.copy(), lat, lon, str(tmp_path / "TEST.WTH"), "TEST")
    else:
        module._write_wth(frame, "TEST", lat, lon, str(tmp_path))
    read = assert_station_line_aligned(tmp_path / "TEST.WTH", lat, lon,
                                       -99 if elev is None else elev)
    tav = float(((frame.TMAX + frame.TMIN) / 2).mean())
    assert read["TAV"] == pytest.approx(tav, abs=0.051)
    assert read["AMP"] == pytest.approx(25.4, abs=0.6)
    assert read["AMP"] != int(read["AMP"])  # decimals survive the read
    assert read["WNDHT"] in (2.0, 10.0)


def test_neutral_writer_station_line_matches_dssat(tmp_path):
    from cropmodel_data.writers import write_wth
    dates = pd.date_range("2023-01-01", "2023-12-31", freq="D")
    tmean = 12.3 - 12.7 * np.cos(2 * np.pi * (dates.day_of_year - 15) / 365.0)
    df = pd.DataFrame(dict(date=dates, radiation_mj_m2=15.0, tmax_c=tmean + 5,
                           tmin_c=tmean - 5, rain_mm=1.0))
    path = tmp_path / "NEUT.WTH"
    write_wth(df, path, -33.912, -100.123, station="NEUT", elevation=450)
    assert_station_line_aligned(path, -33.912, -100.123, 450)
