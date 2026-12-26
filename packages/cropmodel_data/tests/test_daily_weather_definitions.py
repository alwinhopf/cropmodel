"""Day boundaries, daily-mean humidity and dew point of the weather writers."""
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from cropmodel_data import weather_agera5, weather_openmeteo

R_DIR = Path(__file__).resolve().parents[1] / "R/cropmodeldata/R"


def _setting(monkeypatch, module, **values):
    monkeypatch.setattr(module, "get_config_value", lambda path, default=None: values.get(path.split(".")[-1], default))


@pytest.mark.parametrize("configured, sent", [({}, "auto"), ({"timezone": "UTC"}, "UTC")])
def test_openmeteo_asks_for_the_configured_day(monkeypatch, configured, sent):
    _setting(monkeypatch, weather_openmeteo, **configured)
    response = MagicMock(status_code=200)
    response.json.return_value = {"daily": {"time": ["2020-01-01"]}}
    with patch.object(weather_openmeteo.requests, "get", return_value=response) as get:
        weather_openmeteo._fetch_open_meteo(42.0, -93.0, "2020-01-01", "2020-01-01")
    assert get.call_args.kwargs["params"]["timezone"] == sent


def test_openmeteo_files_from_another_day_boundary_are_not_reused(monkeypatch, tmp_path):
    path = tmp_path / "1.WTH"
    path.write_text("$WEATHER DATA: OPEN-METEO ERA5-SEAMLESS (Point ID: 1)\n")     # former header
    assert not weather_openmeteo._same_day_boundary(path)
    path.write_text("$WEATHER DATA: OPEN-METEO ERA5-SEAMLESS (Point ID: 1; days: auto)\n")
    assert weather_openmeteo._same_day_boundary(path)
    _setting(monkeypatch, weather_openmeteo, timezone="UTC")
    assert not weather_openmeteo._same_day_boundary(path)


def test_agera5_humidity_is_a_daily_mean_from_the_dew_point(monkeypatch):
    frame = pd.DataFrame({"TMAX": [30.0, 10.0], "TMIN": [10.0, 10.0], "TDEW": [10.0, 12.0], "RH2M": [35.0, 90.0]})
    # FAO-56 vapour pressures at 10 and 20 degrees C are 1.228 and 2.338 kPa.
    assert weather_agera5._daily_rh2m(frame).tolist() == pytest.approx([100 * 1.228 / 2.338, 100.0], abs=0.2)
    _setting(monkeypatch, weather_agera5, rh2m="15h")
    assert weather_agera5._daily_rh2m(frame).tolist() == [35.0, 90.0]
    _setting(monkeypatch, weather_agera5, rh2m="noon")
    with pytest.raises(ValueError, match="rh2m"):
        weather_agera5._daily_rh2m(frame)


def test_daymet_dew_point_inverts_its_own_vapour_pressure():
    """Both twins must use one set of Magnus constants, so RH is 100 at TDEW = T."""
    python = (Path(weather_agera5.__file__).parent / "weather_daymet.py").read_text(encoding="utf-8")
    r = (R_DIR / "weather_daymet.R").read_text(encoding="utf-8")
    t = np.array([-20.0, 0.0, 15.0, 35.0])
    for text, log in ((python, "np.log"), (r, "log")):
        a, b = map(float, re.search(r"exp\(\((\d+\.\d+) \* .*? \+ (\d+\.\d+)\)\)", text).groups())
        pattern = r"\((\d+\.\d+) \* " + re.escape(log) + r"\(vp_Pa / 611\.2\)\) / \((\d+\.\d+) - "
        d, c = map(float, re.search(pattern, text).groups())
        ln = np.log(np.exp(a * t / (t + b)))
        np.testing.assert_allclose(d * ln / (c - ln), t, atol=1e-9)
