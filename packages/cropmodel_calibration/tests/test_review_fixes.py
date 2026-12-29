"""Regression tests for the repository review of December 2026.

Offline and DSSAT-free. ``testthat/test_review_fixes.R`` asserts the same behaviour
for the R twin.
"""
import json
import re
import warnings
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import test_eval_cache
import test_pipeline
from cropmodel_calibration import config, cv, forecast, orchestrator, weather
from cropmodel_calibration import objective as obj
from cropmodel_calibration.observations import SCHEMA, Observations
from cropmodel_calibration.objective import ObjectiveResult
from cropmodel_calibration.samplers import sample
from cropmodel_calibration.spaces import ParameterSpace, expand_parameter_specs, seed_starts
from cropmodel_calibration.spawn import SpawnResult

ROOT = Path(__file__).resolve().parents[3]
DAY = pd.Timestamp


def _space(n=1, low=0.0, high=10.0, step=None, prior=None):
    names = [f"p{i}" for i in range(n)]
    specs = [{"name": name, "min": low, "max": high, "start": low,
              "prior": prior or {"dist": "uniform"}} for name in names]
    return ParameterSpace(names=names, low=np.full(n, low), high=np.full(n, high),
                          start=np.full(n, low), specs=specs,
                          step=None if step is None else np.full(n, step))


def _scored(value, residuals=None):
    return ObjectiveResult(score=float(value), loglik=-float(value),
                           residuals=pd.DataFrame() if residuals is None else residuals,
                           per_var={}, per_exp_var=pd.DataFrame())


# --- DSSAT output parsing ----------------------------------------------------

def test_summary_and_evaluate_are_read_by_column_position():
    from cropmodel_calibration import dssat_io
    fixtures = ROOT / "packages/cropmodel_runtime/tests/fixtures"
    first = dssat_io.parse_summary(fixtures / "Summary.OUT").iloc[0]
    assert (first["HWAM"], first["CWAM"], first["ADAT"], first["MDAT"]) == (4329, 10788, 2002125, 2002190)


def test_evaluate_treatment_column_is_trno(tmp_path):
    from cropmodel_calibration import dssat_io
    path = tmp_path / "Evaluate.OUT"
    path.write_text("*EVALUATION : X\n\n@RUN EXCODE     TRNO RN CR  HWAMS  HWAMM\n"
                    "   1 UFGA8201MZ    4  1 MZ   2929   2929\n")
    parsed = dssat_io.parse_evaluate(path)
    assert set(parsed["treatment"]) == {4}
    assert set(parsed["variable"]) == {"HWAM"}


# --- frozen parameters and warm starts ---------------------------------------

def _two_parameters(**extra):
    return {"experiments": ["E1", "E2"], "crops": [{"code": "MZ", "cultivar_anchor": "IB1"}],
            "parameters": {"genetic_cultivar": {
                "A": {"active": True, "min": 0, "max": 10, "start": 4, **extra},
                "B": {"active": True, "min": 0, "max": 10, "start": 6}}}}


def test_deselected_parameters_stay_at_their_start_value():
    out = orchestrator._apply_active_subset(_two_parameters(), ["A"])
    assert out["parameters"]["genetic_cultivar"]["A"]["active"] is True
    frozen = {s["name"]: s["start"] for s in config.fixed_parameters(out)}
    assert frozen == {"B": 6}
    staged = orchestrator._apply_staging(
        {**_two_parameters(), "method": {"staging": {"freeze_params": ["A"]}}})
    assert {s["name"] for s in config.fixed_parameters(staged)} == {"A"}


def test_scoped_names_keep_their_parameter_active():
    out = orchestrator._apply_active_subset(_two_parameters(scope="experiment"), ["A__E1"])
    assert out["parameters"]["genetic_cultivar"]["A"]["active"] is True


def test_warm_start_reaches_scoped_parameters():
    cfg = _two_parameters(scope="experiment")
    seed_starts(cfg, {"A__E1": 2.0, "A__E2": 3.0, "B": 7.0})
    specs = [{**spec, "name": name, "group": "genetic_cultivar"}
             for name, spec in cfg["parameters"]["genetic_cultivar"].items()]
    starts = {s["name"]: s["start"] for s in expand_parameter_specs(cfg, specs)}
    assert starts == {"A__E1": 2.0, "A__E2": 3.0, "B": 7.0}


# --- objective ---------------------------------------------------------------

OBJ_CFG = {
    "engine": {"timeseries_outputs": {}, "scalar_outputs": {"grain_yield": "HWAM", "harvest": "HDAP"}},
    "objective": {"weighting": "unified", "weights": {"harvest": 5.0}, "error_model": {}},
}


def _season(**sim):
    return {"E1": SimpleNamespace(
        evaluate=pd.DataFrame([{"treatment": 1, "variable": k, "sim": v[0], "meas": v[1]}
                               for k, v in sim.items()]),
        plantgro=pd.DataFrame({"treatment": [1], "date": [DAY("2021-05-01")], "DAP": [0]}))}


def _obs(*rows):
    return pd.DataFrame(rows, columns=SCHEMA)


def test_in_season_table_does_not_leak_end_of_season_measurements():
    results = _season(HWAM=(900.0, 1000.0))
    assert len(obj.build_residuals(results, _obs(), OBJ_CFG)) == 1
    in_season = {**OBJ_CFG, "source": {"table": _obs()}}
    assert obj.build_residuals(results, _obs(), in_season).empty


def test_harvest_date_is_scored_once():
    obs = _obs(("E1", 1, "HDAT", "phenology", DAY("2021-08-29"), 21241.0, np.nan, 1.0))
    resid = obj.build_residuals(_season(HDAP=(118.0, 120.0)), obs, OBJ_CFG)
    assert len(resid) == 1
    assert resid.iloc[0]["obs"] == 120.0


def test_source_uncertainty_of_dated_events_is_used():
    cfg = {**OBJ_CFG, "objective": {**OBJ_CFG["objective"], "weighting": "sigma"}}
    row = ("E1", 1, "HDAT", "phenology", DAY("2021-08-29"), 21241.0, 2.5)
    resid = obj.build_residuals(_season(HDAP=(118.0, 120.0)), _obs((*row, 1.0)), cfg)
    # 1.0 is the readers' default, so the configured weight still applies.
    assert (resid.iloc[0]["sigma"], resid.iloc[0]["weight"]) == (2.5, 5.0)
    resid = obj.build_residuals(_season(HDAP=(118.0, 120.0)), _obs((*row, 0.5)), cfg)
    assert resid.iloc[0]["weight"] == 0.5


def test_zero_observations_use_the_minimum_error():
    results = _season(HWAM=(2.0, 0.0))
    with pytest.warns(RuntimeWarning, match="Zero observations of grain_yield"):
        assert obj.score(results, _obs(), OBJ_CFG).score > 1e10
    cfg = {**OBJ_CFG, "objective": {**OBJ_CFG["objective"], "error_model": {"grain_yield": {"min": 50}}}}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert obj.score(results, _obs(), cfg).score == pytest.approx((2 / 50) ** 2)
    assert obj._sigma("grain_yield", 1000.0, cfg) == 100.0      # large values keep the percentage
    supplied = _obs(("E1", 1, "HWAM", "scalar", pd.NaT, 0.0, 1e-9, 1.0))
    assert obj.build_residuals(results, supplied, cfg)["sigma"].tolist() == [50.0]


def test_cached_statistics_keep_missing_values(tmp_path):
    from cropmodel_calibration.eval_cache import EvaluationCache
    cache = EvaluationCache(tmp_path)
    stored = _scored(1)
    stored.per_var = {"grain": {"n": 3, "EF": np.nan, "RMSE": np.inf}}
    cache.put("abcd", stored)
    loaded = cache.get("abcd").per_var["grain"]
    assert loaded["n"] == 3 and np.isnan(loaded["EF"]) and loaded["RMSE"] == np.inf


def test_date_uncertainty_is_in_days():
    from cropmodel_calibration.sources.field import FieldMeasurementSource
    assert FieldMeasurementSource({}).error_model("HDAT", 21241.0, {}) == 3.0
    source = FieldMeasurementSource({"error_model": {"ADAT": {"type": "relative", "value": 0.1}}})
    with pytest.warns(RuntimeWarning, match="cannot apply to a date"):
        assert source.error_model("ADAT", 21200.0, {}) == 3.0


def test_fusion_keeps_undated_scalars():
    from cropmodel_calibration.fusion import ObservationFuser
    base = dict(exp_id="E1", treatment=1, variable="HWAM", kind="scalar", date=pd.NaT, weight=1.0,
                quality_flag=0, spatial_res_m=np.nan)
    frame = pd.DataFrame([{**base, "value": 100.0, "sigma": 10.0, "source": "a"},
                          {**base, "value": 200.0, "sigma": 10.0, "source": "b"}])
    merged = ObservationFuser([], {})._inverse_variance_merge(frame)
    assert merged["value"].tolist() == [150.0]


def test_agmip_weights_do_not_depend_on_units(monkeypatch):
    space = _space()
    residuals = pd.DataFrame({"user_var": ["yield", "yield", "date", "date", "perfect"],
                              "resid": [200.0, -200.0, 6.0, -6.0, 0.0],
                              "sigma": [100.0, 100.0, 3.0, 3.0, 1.0]})
    monkeypatch.setattr(orchestrator, "evaluate_thetas",
                        lambda cfg, thetas, **kw: ([_scored(1, residuals)] * len(thetas), None))
    out = orchestrator._agmip_reweight({"calibrator": {"wls_probe_n": 3}}, (space,), 1, 1, False)
    assert out["objective"]["weights"] == {"yield": 0.25, "date": 0.25, "perfect": 0.25}


def test_agmip_weights_ignore_missing_simulations(monkeypatch):
    # A synthetic +1000 penalty says nothing about the error of LAI or biomass.
    residuals = pd.DataFrame({"user_var": ["yield", "lai", "lai", "biomass"],
                              "resid": [200.0, 0.6, 1000.0, 1000.0], "sigma": [100.0, 0.3, 0.3, 500.0],
                              "missing_simulation": [False, False, True, True]})
    monkeypatch.setattr(orchestrator, "evaluate_thetas",
                        lambda cfg, thetas, **kw: ([_scored(1, residuals)] * len(thetas), None))
    cfg = {"calibrator": {"wls_probe_n": 3}, "objective": {"weights": {"biomass": 0.5}}}
    with pytest.warns(RuntimeWarning, match="no simulated values for biomass"):
        out = orchestrator._agmip_reweight(cfg, (_space(),), 1, 1, False)
    assert out["objective"]["weights"] == pytest.approx({"yield": 0.25, "lai": 0.25, "biomass": 0.5})


# --- evaluation cache and ties -----------------------------------------------

def test_failed_evaluations_are_not_cached():
    assert orchestrator._cacheable({"E1": SimpleNamespace(status="success")}, _scored(1))
    assert not orchestrator._cacheable({"E1": SimpleNamespace(status="error")}, _scored(1))
    assert not orchestrator._cacheable({"E1": SimpleNamespace(status="success")}, _scored(np.inf))


def test_ties_go_to_the_lowest_sample_whatever_is_cached(tmp_path, monkeypatch):
    cfg = test_eval_cache._cfg(tmp_path)
    monkeypatch.setattr(orchestrator, "_setup", lambda c: test_eval_cache._setup(cfg, tmp_path))
    evaluate = pd.DataFrame({"treatment": [1], "variable": ["HWAM"], "sim": [90.0], "meas": [100.0]})
    monkeypatch.setattr(orchestrator, "run_many", lambda jobs, **kw: [
        SpawnResult("success", tmp_path, dict(j["theta"]), evaluate=evaluate) for j in jobs])
    orchestrator.evaluate_design(cfg, pd.DataFrame({"P1": [7.0]}), progress=False)
    evaluated = orchestrator.evaluate_design(cfg, pd.DataFrame({"P1": [3.0, 7.0]}), progress=False)
    assert list(evaluated[1]) == [0]


# --- engines -----------------------------------------------------------------

def _abc(score, **bayes):
    from cropmodel_calibration.engines.abc_smc import run_abc_smc
    space = bayes.pop("space", _space())
    cfg = {"calibrator": {"seed": 3}, "method": {"bayesian": {
        "engine": "abc_smc", "n_particles": 400, "oversample": 1, "waves": 5, **bayes}}}
    return run_abc_smc(cfg, lambda thetas: [_scored(score(t)) for t in thetas], space, progress=False)


def _moments(result):
    final = result.design[result.design["weight"] > 0]
    w, x = final["weight"].to_numpy(), final["p0"].to_numpy()
    assert w.sum() == pytest.approx(1)
    assert result.ess == pytest.approx(1 / np.sum(w ** 2))
    mean = w @ x
    return mean, np.sqrt(w @ (x - mean) ** 2)


def test_abc_smc_reproduces_the_prior_when_the_data_say_nothing():
    mean, sd = _moments(_abc(lambda t: 1.0))
    assert mean == pytest.approx(5.0, abs=0.6)
    assert sd == pytest.approx(10 / np.sqrt(12), abs=0.35)
    prior = {"dist": "normal", "mean": 4.0, "sd": 1.0}
    mean, sd = _moments(_abc(lambda t: 1.0, space=_space(prior=prior)))
    assert mean == pytest.approx(4.0, abs=0.35)
    assert sd == pytest.approx(1.0, abs=0.25)


def test_abc_smc_narrows_with_every_wave():
    sds = [_moments(_abc(lambda t: abs(t["p0"] - 3.0), waves=w, oversample=2))[1] for w in (1, 3, 5)]
    assert sds[0] > sds[1] > sds[2]


def test_abc_smc_never_keeps_failed_runs():
    result = _abc(lambda t: np.inf if t["p0"] > 2 else 1.0, n_particles=40)
    kept = result.design[result.design["accepted"]]
    assert (kept["p0"] <= 2).all()


def test_optimizer_without_a_valid_run_raises():
    from cropmodel_calibration.engines.optimizers import OptimizationFailed, run_optimizer
    with pytest.raises(OptimizationFailed, match="no valid candidates"):
        run_optimizer(_space(2), lambda thetas: [np.inf] * len(thetas),
                      method="nelder_mead", seed=1, restarts=1, maxiter=5)


def test_bayesopt_reports_the_simulated_values():
    pytest.importorskip("sklearn")
    from cropmodel_calibration.engines.bayesopt import run_bayesopt
    cfg = {"calibrator": {"seed": 1}, "method": {"bayesian": {
        "engine": "bayesopt", "n_init": 6, "n_iter": 2, "batch_size": 1}}}
    seen = []

    def score(thetas):
        seen.extend(t["p0"] for t in thetas)
        return [_scored(np.inf if t["p0"] > 8 else (t["p0"] - 3) ** 2) for t in thetas]

    result = run_bayesopt(cfg, score, _space(step=0.5), progress=False)
    assert result.best_theta["p0"] in seen
    assert not (result.design["score"] == 1e12).any()
    with pytest.raises(ValueError, match="no valid candidates"):
        run_bayesopt(cfg, lambda thetas: [_scored(np.inf)] * len(thetas), _space(), progress=False)


def test_selection_subspace_keeps_the_writer_step():
    from cropmodel_calibration.engines.selection import _subspace
    assert _subspace(_space(3, step=0.5), ["p1"]).to_theta([1.26]) == {"p1": 1.5}


def test_smc_pf_scores_only_the_selected_treatments(monkeypatch):
    from cropmodel_calibration.engines import smc_pf

    def setup(cfg):
        parts = list(test_pipeline.mock_setup(cfg))
        table = parts[5].table
        parts[5] = Observations(pd.concat([table, table.assign(treatment=2)], ignore_index=True))
        return tuple(parts)

    monkeypatch.setattr(orchestrator, "_setup", setup)
    monkeypatch.setattr("cropmodel_calibration.runner.spawn_and_run", test_pipeline.mock_spawn)
    cfg = {**test_pipeline.BASE_CFG, "method": test_pipeline.METHODS["smc_pf"]}
    result = smc_pf.run_smc_pf(cfg, progress=False)
    assert set(result.best.residuals["treatment"]) == {1}


# --- sampling ----------------------------------------------------------------

@pytest.mark.parametrize("n,d", [(5, 2), (10, 3), (25, 2), (30, 3), (6, 4), (3, 12)])
def test_grid_covers_every_parameter(n, d):
    rows = sample(_space(d), n=n, engine="grid", seed=1, include_start=False)
    assert 1 <= len(rows) <= n
    assert len(rows.drop_duplicates()) == len(rows)
    for name in rows:
        assert rows[name].min() == 0 and rows[name].max() == 10


# --- cross-validation --------------------------------------------------------

def test_overfit_ratio_handles_perfect_and_unknown_fits(tmp_path):
    assert cv._overfit_ratio(0, 5) == np.inf
    assert cv._overfit_ratio(0, 0) == 1
    assert np.isnan(cv._overfit_ratio(2, np.nan))
    assert json.loads(json.dumps(cv._json_safe({"a": {"b": np.inf}}), allow_nan=False)) == {"a": {"b": "Inf"}}


@pytest.mark.parametrize("exp,year,site", [
    ("UFGA8201", "1982", "UFGA"), ("YUKU2101", "2021", "YUKU"), ("12342101", "2021", "1234"),
    ("trial_2019", "2019", "trial_"), ("plain", "plain", "plain")])
def test_fold_labels(exp, year, site):
    assert (orchestrator._year_key(exp), orchestrator._site_key(exp)) == (year, site)


def test_update_frequency_sets_the_checkpoints():
    days = [DAY("2021-06-01") + pd.Timedelta(days=d) for d in (0, 3, 6, 8, 20)]
    assert orchestrator._checkpoint_dates(days, "on_observation") == days
    assert orchestrator._checkpoint_dates(days, "weekly") == [days[2], days[3], days[4]]
    assert orchestrator._checkpoint_dates(days, "biweekly") == [days[3], days[4]]


# --- forecasts ---------------------------------------------------------------

def _curves():
    dates = pd.date_range("2021-06-01", periods=3)
    return [pd.concat([pd.DataFrame({"treatment": t, "date": dates, "LAID": base + shift})
                       for t, base in ((1, 1.0), (2, 5.0))], ignore_index=True) for shift in (0.0, 0.2)]


def test_forecast_uncertainty_excludes_treatment_differences():
    out = forecast.ensemble_percentiles(_curves())
    assert list(out.columns)[0] == "treatment"
    assert (out["p90"] - out["p10"]).max() < 0.2
    anchored = forecast._anchor_by_treatment(
        out, {1: (DAY("2021-06-01"), 2.0), 2: (DAY("2021-06-01"), 5.1)}, "E1", 21)
    first = anchored[anchored["date"] == DAY("2021-06-01")].set_index("treatment")["p50_adj"]
    assert first.to_dict() == pytest.approx({1: 2.0, 2: 5.1})
    unchanged = forecast._anchor_by_treatment(out, (DAY("2021-06-01"), 2.0), "E1", 21)
    pd.testing.assert_frame_equal(unchanged, out)


# --- observation design ------------------------------------------------------

def test_observation_design_uses_sample_weights():
    from cropmodel_calibration.sparse import recommend_observations

    def _table(recommendation):
        return next(v for v in vars(recommendation).values() if isinstance(v, pd.DataFrame))

    def residuals(sim):
        return _scored(1, pd.DataFrame({"user_var": ["lai"], "sim": [sim], "sigma": [1.0], "exp_id": ["E1"],
                                        "treatment": [1], "date": [pd.NaT]}))
    result = SimpleNamespace(design=pd.DataFrame({"sample_id": [7, 3], "weight": [0.75, 0.25]}),
                             obj_results={3: residuals(4.0), 7: residuals(0.0)}, best=None)
    out = recommend_observations(result, [{"variable": "lai"}])
    assert _table(out)["utility"].iloc[0] == pytest.approx(3.0)      # 0.75*1^2 + 0.25*3^2
    result.obj_results = {3: residuals(4.0)}
    with pytest.warns(RuntimeWarning, match="keep_all_objectives"):
        assert np.isnan(_table(recommend_observations(result, [{"variable": "lai"}]))["utility"].iloc[0])


# --- plotting ----------------------------------------------------------------

def test_score_funnel_ignores_failed_runs(tmp_path, monkeypatch):
    from cropmodel_calibration import viz
    design = pd.DataFrame({"sample_id": range(4), "p0": range(4), "score": [1.0, 2.0, np.inf, 1.5],
                           "weight": [0.5, 0.2, 0.0, 0.3]})
    seen = []
    original = viz.plt.Axes.hist
    monkeypatch.setattr(viz.plt.Axes, "hist",
                        lambda self, x, **kw: seen.append(list(x)) or original(self, x, **kw))
    viz.plot_score_funnel(SimpleNamespace(design=design, glue=None, cfg={}), tmp_path / "funnel.png")
    assert seen == [[1.0, 2.0, 1.5]]
    assert (tmp_path / "funnel.png").stat().st_size > 0


# --- configuration spelling --------------------------------------------------

def test_misspelled_keys_are_reported():
    cfg = {"objective": {"wieghting": "sigma"}, "method": {"bayesian": {"n_partcles": 5}},
           "parameters": {"genetic_cultivar": {"P1": {"min": 0, "max": 1, "strat": 0.5, "my_label": "x"}}}}
    errors, unknown = config._misspelled_keys(cfg)
    assert [re.search("mean '(.*)'", e).group(1) for e in errors] == ["n_particles", "weighting", "start"]
    assert unknown == ["parameters.genetic_cultivar.P1.my_label"]


def test_r_and_python_know_the_same_keys():
    text = (ROOT / "packages/cropmodel_calibration/R/cropmodelcalibration/R/config.R").read_text(encoding="utf-8")
    block = text[text.index(".CONFIG_KEYS <- list("):]
    pairs = re.findall(r'^\s*`([^`]+)` = "([^"]*)"', block[:block.index("\n)\n")], re.M)
    r_keys = {("" if name == "(top)" else name): sorted(value.split()) for name, value in pairs}
    assert r_keys == {name: sorted(value.split()) for name, value in config.CONFIG_KEYS.items()}


def test_shipped_configs_have_no_misspelled_keys():
    yaml = pytest.importorskip("yaml")
    checked = 0
    for path in (ROOT / "packages/cropmodel_calibration").rglob("*.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "calibrator" in data:
            assert config._misspelled_keys(data) == ([], []), path
            checked += 1
    assert checked


# --- weather gap filling -----------------------------------------------------

def _daily(n=20):
    return pd.DataFrame({"date": pd.date_range("2024-05-01", periods=n), "SRAD": 20.0, "TMAX": 30.0,
                         "TMIN": 15.0, "RAIN": 1.0})


@pytest.mark.parametrize("method", ["persistence", "climatology"])
def test_gap_fill_covers_unpublished_days(method):
    df = _daily()
    df.loc[17:, "SRAD"] = np.nan                    # radiation lags behind temperature
    df.loc[5, "RAIN"] = np.nan                      # an older gap is not ours to invent
    out = weather.fill_gap(df, "2024-05-22", method=method)
    assert out["SRAD"].tolist() == [20.0] * 22
    assert out.loc[out["RAIN"].isna()].index.tolist() == [5]
    assert out.index[out["filled"]].tolist() == [17, 18, 19, 20, 21]


def test_incomplete_nasa_power_responses_are_refreshed(tmp_path, monkeypatch):
    import io
    import os
    import urllib.request
    payload = {"complete": False}

    def urlopen(url, timeout):
        days = ["20240501", "20240502"]
        values = {p: dict.fromkeys(days, 10.0) for p in weather._POWER_MAP}
        if not payload["complete"]:
            values["ALLSKY_SFC_SW_DWN"]["20240502"] = -999
        return io.BytesIO(json.dumps({"properties": {"parameter": values}}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    provider = weather.NasaPowerProvider({"weather": {"cache_dir": str(tmp_path)}})
    ask = ("X", 40.0, -90.0, "2024-05-01", "2024-05-02")
    assert provider.fetch(*ask)["SRAD"].isna().sum() == 1
    payload["complete"] = True
    assert provider.fetch(*ask)["SRAD"].isna().sum() == 1    # same day: reuse
    cached = next(tmp_path.glob("power_*.json"))
    os.utime(cached, (cached.stat().st_atime, cached.stat().st_mtime - 2 * 86400))
    assert provider.fetch(*ask)["SRAD"].isna().sum() == 0
