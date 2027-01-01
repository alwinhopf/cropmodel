"""Best-fitting curves: shares of several objectives, range, weather end, in-season run.

testthat/test_best_curves.R asserts the same; the numbers are in
fixtures/best_curve_cases.json.
"""
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from cropmodel_calibration import forecast as fc
from cropmodel_calibration import objective as obj
from cropmodel_calibration import orchestrator
from cropmodel_calibration.adapters import apsim
from cropmodel_calibration.config import _deep_merge, DEFAULTS, validate_config
from cropmodel_calibration.dssat_io import parse_weather_end
from cropmodel_calibration.spawn import SpawnResult, _stop_with_weather

CASES = json.loads((Path(__file__).parent / "fixtures/best_curve_cases.json").read_text())
DAY = pd.Timestamp


# ---- several objectives with chosen shares ------------------------------------------

@pytest.mark.parametrize("case", CASES["targets"]["shares"], ids=lambda case: str(case["targets"]))
def test_shares_are_normalised_and_accept_own_and_model_names(case):
    cfg = {"engine": CASES["targets"]["engine"], "objective": {"targets": case["targets"]}}
    assert obj.objective_targets(cfg) == pytest.approx(case["expected"])


@pytest.mark.parametrize("case", CASES["targets"]["errors"], ids=lambda case: case["message"])
def test_unusable_targets_are_rejected(case):
    cfg = {"engine": CASES["targets"]["engine"], "objective": case["objective"]}
    with pytest.raises(ValueError, match=case["message"]):
        obj.objective_targets(cfg)
    assert case["message"] in _validation_error(cfg)


def test_apsim_targets_accept_report_variables():
    cfg = {"model": {"platform": "apsim"}, "objective": {"targets": {"Biomass": 1, "leaf": 3}},
           "engine": {"timeseries_outputs": {"leaf": "LAI"}},
           "apsim": {"reports": {"timeseries": {"table": "Daily", "variables": ["LAI", "Biomass"]}}}}
    assert obj.objective_targets(cfg) == {"Biomass": 0.25, "leaf": 0.75}
    observed = pd.DataFrame({"variable": ["LAI", "leaf", "Biomass", "Nitrogen"], "kind": "timeseries"})
    assert obj.unmatched_variables(observed, cfg) == ["Nitrogen"]


def _score(targets):
    scoring = CASES["scoring"]
    growth = pd.DataFrame(scoring["plantgro"]).assign(treatment=1, date=lambda d: pd.to_datetime(d["date"]))
    observed = pd.DataFrame(scoring["observations"]).assign(
        exp_id="E1", treatment=1, kind="timeseries", sigma=np.nan, weight=1.0,
        date=lambda d: pd.to_datetime(d["date"]))
    cfg = {"engine": CASES["targets"]["engine"], "objective": {
        "targets": targets, "error_model": {v: {"type": "absolute", "value": s} for v, s in scoring["sigma"].items()}}}
    run = SimpleNamespace(status="success", plantgro=growth, evaluate=pd.DataFrame())
    return obj.score({"E1": run}, observed, cfg)


@pytest.mark.parametrize("case", CASES["scoring"]["cases"], ids=lambda case: str(case["targets"]))
def test_shares_balance_the_variables_whatever_their_number_of_observations(case):
    result = _score(case["targets"])
    weights = result.residuals.groupby("user_var")["weight"].first().to_dict()
    assert weights == pytest.approx(case["row_weights"])
    assert result.score == pytest.approx(case["score"])
    assert result.loglik == pytest.approx(case["loglik"])


def _validation_error(changes):
    cfg = _deep_merge(DEFAULTS, {
        "source": {"hemp_dir": "."}, "experiments": ["E1"], "crops": [{"code": "HM"}],
        "parameters": {"cultivar": {"p": {"active": True, "min": 0, "max": 1, "start": 0.5}}}, **changes})
    with pytest.raises(ValueError) as caught:
        validate_config(cfg)
    return str(caught.value)


def test_settings_are_checked_when_the_configuration_is_read():
    engine = CASES["targets"]["engine"]
    message = _validation_error({"engine": engine, "objective": {"targets": {"LAI": 1}},
                                 "method": {"staged": {"active": True}},
                                 "forecast": {"curve_weighting": "nearest", "curve_weight_power": 0, "end": "later"}})
    for part in ("method.staged", "forecast.curve_weighting", "forecast.curve_weight_power", "forecast.end"):
        assert part in message
    with pytest.raises(ValueError, match="method.staged"):
        orchestrator.calibrate({"_sparse_applied": True, "objective": {"targets": ["LAI"]},
                                "method": {"staged": {"active": True}}})


# ---- range and best curve -----------------------------------------------------------

@pytest.mark.parametrize("case", CASES["quantiles"], ids=lambda case: str(case["weights"]))
def test_weighted_range(case):
    curves = [pd.DataFrame({"date": [DAY("2021-06-01")], "LAID": [value]}) for value in case["values"]]
    table = fc.ensemble_percentiles(curves, weights=case["weights"], best=0)
    assert table[["p10", "p50", "p90"]].iloc[0].tolist() == pytest.approx(case["expected"])
    assert table["best"].iloc[0] == case["values"][0]
    assert table["mean"].iloc[0] == pytest.approx(np.average(case["values"], weights=case["weights"]))


def test_range_is_per_treatment_and_counts_the_curves_that_still_run():
    dates = pd.date_range("2021-06-01", periods=2)
    curves = [pd.DataFrame({"date": dates, "treatment": 1, "LAID": [1.0, 2.0]}), pd.DataFrame(), None,
              pd.concat([pd.DataFrame({"date": dates[:1], "treatment": 1, "LAID": [3.0]}),
                         pd.DataFrame({"date": dates, "treatment": 2, "LAID": [5.0, 6.0]})])]
    table = fc.ensemble_percentiles(curves, best=0)
    assert table["treatment"].tolist() == [1, 1, 2, 2]
    assert table["n"].tolist() == [2, 1, 1, 1]
    assert table["p50"].tolist() == [2.0, 2.0, 5.0, 6.0]
    assert table["best"].tolist()[:2] == [1.0, 2.0] and table["best"].isna().tolist()[2:] == [True, True]
    assert list(fc.ensemble_percentiles([], best=0)) == ["date", "best", "p10", "p50", "p90", "mean", "n"]


@pytest.mark.parametrize("case", CASES["curve_weights"], ids=lambda case: str(case["scores"]))
def test_curves_closer_to_the_observations_count_more(case):
    cfg = {"objective": case["objective"], "forecast": {
        "curve_weighting": "inverse_error", "curve_weight_power": case["power"]}}
    assert fc._curve_weights(case["scores"], cfg).tolist() == pytest.approx(case["expected"])
    cfg["forecast"]["curve_weighting"] = "none"
    assert fc._curve_weights(case["scores"], cfg).tolist() == [1.0] * len(case["scores"])


def test_best_curve_and_range_are_anchored_separately():
    case = CASES["anchor"]
    table = pd.DataFrame({"date": pd.to_datetime(case["date"]), "best": case["best"], "p50": case["p50"]})
    out = fc.anchor_correction(table, case["observed"], case["date"][1], decay_days=2)
    assert out["best_adj"].tolist() == pytest.approx(case["best_adj"])
    assert out["p50_adj"].tolist() == pytest.approx(case["p50_adj"])


def _result(scores=(3.0, 1.0, np.inf, 1.0, 2.0), rates=(5.0, 7.0, 6.0, 7.0, 4.0)):
    return SimpleNamespace(best_theta={"rate": 7.0}, best=SimpleNamespace(score=1.0), experiments=["E1"],
                           space=SimpleNamespace(names=["rate"]),
                           design=pd.DataFrame({"sample_id": range(5), "rate": rates, "score": scores}))


def test_selected_curves_are_the_best_distinct_ones():
    cfg = {"objective": {"targets": ["LAI"]}, "forecast": {"n_ensemble": 10, "curve_weighting": "inverse_error"}}
    curves = fc.selected_curves(cfg, _result())
    assert curves["rate"].tolist() == [7.0, 4.0, 5.0]           # no duplicate, no failed set
    assert curves["best"].tolist() == [True, False, False]
    assert curves["error"].tolist() == [1.0, 2.0, 3.0]
    assert curves["weight"].tolist() == pytest.approx([1, 1 / 4, 1 / 9])
    cfg["forecast"]["n_ensemble"] = 0
    assert fc.selected_curves(cfg, _result())["rate"].tolist() == [7.0]


def test_forecast_end():
    assert fc.forecast_end({}) is None
    assert fc.forecast_end({"forecast": {"end": "as_of"}}, "2021-07-01") == DAY("2021-07-01")
    assert fc.forecast_end({"forecast": {"end": "2021-08-01"}}) == DAY("2021-08-01")
    with pytest.raises(ValueError, match="as-of date"):
        fc.forecast_end({"forecast": {"end": "as_of"}})


def test_observations_outside_all_curves_are_found():
    def tested(sims):
        return SimpleNamespace(residuals=pd.DataFrame({
            "exp_id": "E1", "treatment": 1, "user_var": ["LAI", "LAI", "grain"],
            "date": [DAY("2021-06-01"), DAY("2021-06-02"), pd.NaT], "obs": [2.0, 9.0, 50.0],
            "sigma": [0.5, 0.5, 1.0], "sim": sims, "missing_simulation": [False, False, True]}))
    table = fc.observation_coverage([tested([2.4, 3.0, 1050.0]), tested([4.0, 5.0, 1050.0])])
    assert table["sim_min"].tolist()[:2] == [2.4, 3.0] and table["sim_max"].tolist()[:2] == [4.0, 5.0]
    assert table["inside"].tolist() == [True, False, False]     # 2.0 is within one sigma of 2.4
    assert np.isnan(table["sim_min"].iloc[2])


# ---- where the weather ends ---------------------------------------------------------

def test_dssat_weather_end_and_repeated_last_day(tmp_path):
    case = CASES["warning_out"]
    (tmp_path / "WARNING.OUT").write_text("\n".join(case["lines"]))
    assert parse_weather_end(tmp_path / "WARNING.OUT") == {
        int(trt): DAY(day) for trt, day in case["expected"].items()}
    assert parse_weather_end(tmp_path / "missing.OUT") == {}
    dates = pd.date_range("2021-07-03", periods=3)              # DSSAT repeats 07-04 as 07-05
    outputs = {"plantgro": pd.concat([pd.DataFrame({"treatment": trt, "date": dates}) for trt in (1, 2)])}
    ends = _stop_with_weather(outputs, tmp_path)
    assert ends == {1: DAY("2021-07-04"), 12: DAY("2020-12-30")}
    assert outputs["plantgro"].groupby("treatment")["date"].max().tolist() == [DAY("2021-07-04"), DAY("2021-07-05")]


@pytest.mark.parametrize("case", CASES["weather_files"], ids=lambda case: case["name"])
def test_last_day_of_apsim_weather_files(tmp_path, case):
    path = tmp_path / case["name"]
    path.write_text("\n".join(case["lines"]))
    assert apsim.last_weather_day(path) == (None if case["last"] is None else DAY(case["last"]))


def test_provider_weather_stops_before_unpublished_days(tmp_path, monkeypatch):
    from cropmodel_calibration import weather
    published = pd.DataFrame({
        "date": pd.date_range("2021-07-01", periods=4), "SRAD": [20, np.nan, 21, np.nan],
        "TMAX": [30, 31, 32, np.nan], "TMIN": [20, 21, 22, np.nan], "RAIN": [0, 0, 1, np.nan]})
    monkeypatch.setattr(weather.NasaPowerProvider, "fetch", lambda self, *args: published)
    path = weather.acquire_wth({"weather": {"provider": "nasa_power"}}, station="TEST", lat=1, lon=2,
                               start="2021-07-01", end="2021-07-04", out_path=tmp_path / "TEST2101.WTH")
    assert weather.read_wth(path)["date"].max() == DAY("2021-07-03")


# ---- in-season run with an APSIM stand-in -------------------------------------------
# LAI = rate * day / 10 and biomass = 100 * rate * day. Weather lasts 10 days, the clock 20.

FAKE_APSIM = r"""
import datetime, pathlib, re, sys
text = pathlib.Path(sys.argv[sys.argv.index('--apply') + 1]).read_text()
candidate = pathlib.Path(re.search(r'^save (.+)$', text, re.M).group(1))
candidate.write_text('{}')
rate = float(re.search(r'^\[Mock\]\.Rate=(.+)$', text, re.M).group(1))
end = re.search(r'^\.Simulations\.Field\.Clock\.End=(.+)$', text, re.M)
start = datetime.date(2000, 1, 1)
days = (datetime.date.fromisoformat(end.group(1)) - start).days + 1 if end else 20
if days > 10:
    sys.exit('the clock passed the weather record')
rows = [f'{start + datetime.timedelta(days=d - 1)},{rate * d / 10},{100 * rate * d}' for d in range(1, days + 1)]
candidate.with_name(candidate.stem + '.Daily.csv').write_text('Date,LAI,Biomass\n' + '\n'.join(rows) + '\n')
"""


def _season(tmp_path, observed, objective=None, forecast=None):
    (tmp_path / "fake.py").write_text(FAKE_APSIM)
    (tmp_path / "site.met").write_text(
        "year day radn\n() () (MJ)\n" + "\n".join(f"2000 {day} 20" for day in range(1, 11)))
    model = {"$type": "Models.Core.Simulations, Models", "Name": "Simulations", "Children": [
        {"$type": "Models.Core.Simulation, Models", "Name": "Field", "Children": [
            {"$type": "Models.Climate.Weather, Models", "Name": "Weather", "FileName": "site.met"},
            {"$type": "Models.Clock, Models", "Name": "Clock", "End": "2000-01-20T00:00:00"}]}]}
    (tmp_path / "base.apsimx").write_text(json.dumps(model))
    table = pd.DataFrame([{"exp_id": "E1", "treatment": 1, "variable": variable, "kind": kind,
                           "date": DAY(date), "value": value} for variable, kind, date, value in observed])
    return _deep_merge(DEFAULTS, {
        "_config_path": str(tmp_path / "config.yaml"), "model": {"platform": "apsim_ng"},
        "apsim": {"command": [sys.executable, str(tmp_path / "fake.py")],
                  "experiments": {"E1": {"file": "base.apsimx"}},
                  "reports": {"timeseries": {"table": "Daily", "variables": ["LAI", "Biomass"]},
                              "scalar": {"table": "Harvest", "variables": ["Yield"]}}},
        "calibrator": {"name": "season", "workdir": str(tmp_path / "work"), "num_cores": 4,
                       "results_dir": str(tmp_path / "results"), "cache_evaluations": False},
        "source": {"table": table.assign(sigma=np.nan, weight=1.0)}, "experiments": ["E1"],
        "engine": {"timeseries_outputs": {"leaf": "LAI", "biomass": "Biomass"}, "scalar_outputs": {"grain": "Yield"}},
        "parameters": {"model_parameter": {"rate": {"active": True, "min": 1.0, "max": 3.0, "start": 1.0,
                                                    "apsim_path": "[Mock].Rate"}}},
        "objective": {"targets": {"leaf": 0.5, "biomass": 0.5}, **(objective or {}),
                      "error_model": {"leaf": {"type": "absolute", "value": 0.05},
                                      "biomass": {"type": "absolute", "value": 50.0}}},
        "method": {"sample": {"engine": "grid", "n": 5}},
        "assimilation": {"recalibration": {"recal_sample_size": 5}},
        "forecast": {"active": True, "variables": ["leaf", "Biomass"], **(forecast or {})}})


def _series(variable, rate, days, shift=0.0):
    unit = 0.1 if variable in ("LAI", "leaf") else 100
    return [(variable, "timeseries", f"2000-01-{day:02d}", unit * rate * day + shift) for day in days]


def test_curves_follow_the_weather_after_the_last_observation(tmp_path, caplog):
    # LAI observations stop on day 4, biomass goes on; day 11 has no weather.
    observed = (_series("LAI", 2, (2, 4), 0.02) + _series("biomass", 2, (2, 4, 8), 30.0)
                + _series("biomass", 2, (11,)) + [("Yield", "scalar", pd.NaT, 999.0)])
    cfg = _season(tmp_path, observed, forecast={"curve_weighting": "inverse_error"})
    with caplog.at_level(logging.WARNING):
        out = orchestrator.nowcast(cfg, "2000-01-12", progress=False)
    assert out["best_theta"] == {"rate": 2.0}
    assert out["weather_end"] == {"E1": {1: DAY("2000-01-10")}}
    assert "the weather ends on 2000-01-10, before 2000-01-12" in caplog.text
    assert "E1: 1 observation(s) of biomass after the last day with weather (2000-01-10) are left out" in caplog.text

    leaf, biomass = out["forecast"]["leaf"]["E1"], out["forecast"]["Biomass"]["E1"]
    for table, last, step in ((leaf, 4, 0.2), (biomass, 8, 200)):
        assert table["date"].tolist() == list(pd.date_range("2000-01-01", "2000-01-10"))
        assert table["best"].tolist() == pytest.approx([step * day for day in range(1, 11)])
        assert table["phase"].tolist() == ["fitted"] * last + ["predicted"] * (10 - last)
        assert (table["p10"] < table["best"]).all() and (table["p90"] > table["best"]).all()
    # Each variable starts from its own last observation.
    assert leaf["best_adj"].iloc[3] == pytest.approx(0.82)
    assert biomass["best_adj"].iloc[7] == pytest.approx(1630)
    assert out["last_obs"]["biomass"]["E1"][1] == (DAY("2000-01-08"), pytest.approx(1630))

    curves, targets = out["curves"], out["targets"].set_index("variable")
    assert sorted(curves["rate"]) == [1.0, 1.5, 2.0, 2.5, 3.0]
    assert curves["weight"].iloc[0] == 1 and curves["weight"].is_monotonic_decreasing
    assert targets["share"].to_dict() == {"leaf": 0.5, "biomass": 0.5}
    assert targets["n_obs"].to_dict() == {"leaf": 2, "biomass": 3}
    assert targets["error"].to_dict() == pytest.approx({"leaf": 0.4, "biomass": 0.6})
    assert out["coverage"]["inside"].all() and len(out["coverage"]) == 5
    assert "End" not in json.dumps(cfg["apsim"])                # the caller's settings stay as they were


@pytest.mark.parametrize("shares, rate", [({"leaf": 0.9, "biomass": 0.1}, 1.5), ({"leaf": 0.1, "biomass": 0.9}, 2.5)])
def test_the_larger_share_decides_between_conflicting_observations(tmp_path, shares, rate):
    observed = _series("LAI", 1.5, (5,)) + _series("biomass", 2.5, (2, 4, 6, 8))
    cfg = _season(tmp_path, observed, {"targets": shares}, {"active": False})
    out = orchestrator.nowcast(cfg, "2000-01-09", progress=False)
    assert out["best_theta"] == {"rate": rate} and out["forecast"] == {}


def test_missing_and_unreachable_observations_are_reported(tmp_path, caplog):
    observed = _series("biomass", 5, (6,)) + _series("LAI", 2, (9,))
    with caplog.at_level(logging.WARNING):
        out = orchestrator.nowcast(_season(tmp_path, observed, forecast={"end": "as_of"}), "2000-01-07", progress=False)
    assert "No observations of leaf up to 2000-01-07: the curves are chosen from biomass alone" in caplog.text
    assert "1 of 1 observations lie outside the range of all 6 tested curves (biomass: 1)" in caplog.text
    leaf = out["forecast"]["leaf"]["E1"]
    assert leaf["date"].max() == DAY("2000-01-07") and set(leaf["phase"]) == {"predicted"}
    assert "best_adj" not in leaf and "best_adj" in out["forecast"]["Biomass"]["E1"]
    with pytest.raises(ValueError, match="No dated observation up to 2000-01-05"):
        orchestrator.nowcast(_season(tmp_path, observed), "2000-01-05", progress=False)


def test_simulation_end_dates_follow_the_weather(tmp_path, caplog):
    cfg = _season(tmp_path, _series("LAI", 2, (4,)))
    clock = ".Simulations.Field.Clock.End"
    adapter = apsim.APSIMAdapter()
    cfg["apsim"]["overrides"] = {"[Clock].End": "2000-01-08"}
    assert adapter.limit_to_weather(cfg) == {}                  # ends before the weather does
    cfg["apsim"]["overrides"] = {"[Clock].End": "20/01/2000"}
    assert adapter.limit_to_weather(cfg) == {} and "is not a YYYY-MM-DD date" in caplog.text
    cfg["apsim"]["overrides"] = {}
    assert adapter.limit_to_weather(cfg) == {"E1": DAY("2000-01-10")}
    assert cfg["apsim"]["experiments"]["E1"]["overrides"] == {clock: "2000-01-10"}
    optional = {block["table"]: block.get("optional", False) for block in cfg["apsim"]["reports"]}
    assert optional == {"Daily": False, "Harvest": True}


def test_synthetic_weather_is_switched_off(caplog):
    cfg = {"weather": {"gap_fill": "climatology", "horizon": 14}}
    with caplog.at_level(logging.WARNING):
        assert orchestrator._observed_weather_only(cfg) == {}
    assert cfg["weather"] == {"gap_fill": "none", "horizon": 0} and "observed weather only" in caplog.text


def test_dssat_curves_accept_own_names():
    growth = pd.DataFrame({"treatment": 1, "date": [DAY("2021-06-01")], "LAID": [2.0]})
    run = SpawnResult(status="success", run_dir=Path("."), theta={}, plantgro=growth, evaluate=pd.DataFrame())
    assert fc.forecast_curve(run, {"engine": CASES["targets"]["engine"]}, "LAI")["LAI"].tolist() == [2.0]


def test_command_line_writes_the_prediction_and_its_basis(tmp_path, monkeypatch, capsys):
    from cropmodel_calibration import cli
    cfg = _season(tmp_path, _series("LAI", 2, (2, 4)) + _series("biomass", 2, (2, 8)))
    monkeypatch.setattr(cli, "load_config", lambda path: cfg)
    monkeypatch.setattr(sys, "argv", ["dssatcal", "config.yaml", "--nowcast", "2000-01-09", "--n", "3", "--no-progress"])
    cli.main()
    folder = tmp_path / "results" / "season"
    assert len(pd.read_csv(folder / "nowcast_curves.csv")) == 3                # --n sets the number of runs
    assert pd.read_csv(folder / "nowcast_targets.csv")["variable"].tolist() == ["leaf", "biomass"]
    assert len(pd.read_csv(folder / "nowcast_coverage.csv")) == 4
    assert {"best", "p10", "phase"} <= set(pd.read_csv(folder / "forecast_leaf.csv"))
    assert "Fit of the best curve" in capsys.readouterr().out
