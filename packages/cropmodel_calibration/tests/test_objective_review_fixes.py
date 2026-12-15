"""Regressions for the December 2026 objective review fixes."""
import numpy as np
import pandas as pd
import pytest

from cropmodel_calibration import objective as obj


def _series(sim, obs, dates):
    df = pd.DataFrame(dict(exp_id="E", user_var="LAI", dssat="LAID", treatment=1,
                           kind="timeseries", date=dates, obs=obs, sim=sim,
                           sigma=0.3, weight=1.0, missing_simulation=False))
    df["resid"] = df.sim - df.obs
    return df


def _weighted_total(df, cfg):
    d = obj._downweight_autocorr(df, cfg)
    return float((obj._weighted_loss(d, cfg) * d.weight).sum()), d


def test_autocorr_weights_do_not_depend_on_candidate_residuals():
    n = 60
    dates = pd.date_range("2020-05-01", periods=n, freq="2D")
    t = np.arange(n)
    obs = 5 / (1 + np.exp(-(t - 30) / 6)) + 0.1
    noisy = obs + np.random.default_rng(1).normal(0, 0.3, n)
    lagged = 5 / (1 + np.exp(-(t - 36) / 6)) + 0.1   # 12-day phenology lag
    cfg = {"objective": {"obs_autocorr": True}}
    noisy_loss, a = _weighted_total(_series(noisy, obs, dates), cfg)
    lagged_loss, b = _weighted_total(_series(lagged, obs, dates), cfg)
    assert np.allclose(a.weight, b.weight)
    assert lagged_loss > noisy_loss  # the larger systematic error must score worse


def test_autocorr_settings_forms():
    dates = pd.Series(pd.date_range("2020-01-01", periods=5, freq="7D"))
    assert obj._series_rho(dates, {"rho": 0.4}) == 0.4
    rho = obj._series_rho(dates, obj._autocorr_settings({"objective": {"obs_autocorr": {"correlation_days": 7}}}))
    assert rho == pytest.approx(np.exp(-1.0))
    assert obj._autocorr_settings({"objective": {"obs_autocorr": False}}) is None
    with pytest.raises(ValueError):
        obj._autocorr_settings({"objective": {"obs_autocorr": {"rho": 1.0}}})


def test_metrics_exclude_missing_simulation_placeholders():
    resid = pd.DataFrame(dict(
        exp_id=["E", "E", "E"], user_var=["yield"] * 3, treatment=[1, 2, 3],
        obs=[1000.0, 2000.0, 3000.0], sim=[1100.0, 1900.0, 4000.0],
        missing_simulation=[False, False, True]))
    m = obj._metrics_by(resid, "user_var")["yield"]
    assert m["n"] == 2 and m["n_missing"] == 1
    assert m["RMSE"] == pytest.approx(100.0)


def test_sigma_floor_options():
    cfg = {"objective": {"error_model": {"LAI": {"type": "relative", "value": 0.1, "floor": 0.2}}}}
    assert obj._sigma("LAI", 0.01, cfg) == pytest.approx(0.2)
    assert obj._sigma("LAI", 5.0, cfg) == pytest.approx(0.5)
    cfg = {"objective": {"sigma_floor": {"LAI": 0.15}}}
    assert obj._sigma("LAI", 0.01, cfg) == pytest.approx(0.15)
    assert obj._sigma("biomass", 0.01, {"objective": {"sigma_floor": {"default": 5}}}) == 5
    assert obj._sigma("LAI", 0.01, {}) == pytest.approx(0.001)  # unchanged default
