"""Regressions for the December 2026 objective review fixes."""
from types import SimpleNamespace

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


# The cases below run on DSSAT output; testthat/test_objective_review_fixes.R scores the
# same numbers and expects the same results.
OBS_COLUMNS = ["exp_id", "treatment", "variable", "kind", "date", "value", "sigma", "weight"]


def _dssat_cfg(**objective):
    return {"engine": {"scalar_outputs": {"yield": "HWAM"}, "timeseries_outputs": {"lai": "LAID"}},
            "objective": objective}


def _dssat_run(evaluate=None, plantgro=None):
    return {"E": SimpleNamespace(status="success", evaluate=evaluate, plantgro=plantgro)}


@pytest.mark.parametrize("source", ["evaluate", "table"])
def test_failed_dssat_yield_is_penalised_or_rejected(source):
    measured = [3200.0, 3100.0, 3000.0]
    evaluate = pd.DataFrame(dict(treatment=[1, 2, 3], variable="HWAM", sim=[3000.0, np.nan, 3100.0], meas=measured))
    table = pd.DataFrame(columns=OBS_COLUMNS)
    if source == "table":   # the observation table replaces Evaluate.OUT's measured values
        table = pd.DataFrame([("E", trt, "HWAM", "scalar", pd.NaT, value, np.nan, 1.0)
                              for trt, value in zip([1, 2, 3], measured)], columns=OBS_COLUMNS)
    results = _dssat_run(evaluate=evaluate)
    scored = obj.score(results, table, _dssat_cfg())
    assert scored.residuals["missing_simulation"].tolist() == [False, True, False]
    assert scored.score == pytest.approx(((200 / 320) ** 2 + 1e6 + (100 / 300) ** 2) / 3)
    assert scored.loglik == pytest.approx(-0.5 * ((200 / 320) ** 2 + 1e6 + (100 / 300) ** 2))
    assert scored.per_var["yield"]["n_missing"] == 1
    assert scored.per_var["yield"]["RMSE"] == pytest.approx(np.sqrt((200 ** 2 + 100 ** 2) / 2))
    for policy in ("reject", "Reject"):
        assert obj.score(results, table, _dssat_cfg(missing_simulation_policy=policy)).score == np.inf


def test_observation_after_the_simulated_season_is_missing_unless_carried_forward():
    plantgro = pd.DataFrame(dict(treatment=1, date=pd.date_range("2020-06-01", periods=3), DAP=[1, 2, 3],
                                 LAID=[1.0, 2.0, 4.0]))
    table = pd.DataFrame([("E", 1, "LAID", "timeseries", pd.Timestamp(day), value, np.nan, 1.0)
                          for day, value in (("2020-06-02", 2.0), ("2020-06-13", 5.0))], columns=OBS_COLUMNS)
    results = _dssat_run(plantgro=plantgro)
    for cfg in (_dssat_cfg(), _dssat_cfg(timeseries_after_simulation_policy="missing")):
        scored = obj.score(results, table, cfg)
        assert scored.residuals["missing_simulation"].tolist() == [False, True]
        assert scored.score == pytest.approx((1000 / 0.5) ** 2 / 2)
    carried = obj.score(results, table, _dssat_cfg(timeseries_after_simulation_policy="carry_forward"))
    assert carried.residuals["sim"].tolist() == [2.0, 4.0]
    assert not carried.residuals["missing_simulation"].any()
    assert carried.score == pytest.approx((1 / 0.5) ** 2 / 2)
