"""SMC weighting, ES-MDA missing simulations and history-matching disclosure."""
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from cropmodel_calibration import objective
from cropmodel_calibration.engines import smc_pf
from cropmodel_calibration.engines.es_mda import _obs_vectors
from cropmodel_calibration.engines.history import run_history_matching
from cropmodel_calibration.objective import ObjectiveResult

from test_smc_pf import mock_setup, mock_spawn_and_run


def _smc_cfg(**objective_options):
    return {
        "calibrator": {"name": "t", "seed": 42, "workdir": "w", "dssat_dir": "d", "num_cores": 1,
                       "cache_evaluations": False},
        "method": {"sample": {"engine": "lhs", "n": 12},
                   "bayesian": {"engine": "smc_pf", "n_particles": 12, "ess_frac": 0.0}},
        "engine": {"timeseries_outputs": {"biomass": "CWAD"}, "scalar_outputs": {"grain_yield": "HWAM"}},
        "objective": {"weighting": "unified", "error_model": {
            "biomass": {"type": "absolute", "value": 10.0},
            "grain_yield": {"type": "absolute", "value": 150.0}}, **objective_options},
    }


@pytest.mark.parametrize("likelihood", ["gaussian", {"type": "student_t", "df": 3}, {"type": "huber", "delta": 1.0}])
def test_smc_weights_follow_the_configured_likelihood(likelihood):
    # Without resampling the final weights are the normalised full likelihood, so
    # they must match the log-likelihood that score() reports for each particle.
    with patch("cropmodel_calibration.orchestrator._setup", side_effect=mock_setup), \
            patch("cropmodel_calibration.runner.spawn_and_run", side_effect=mock_spawn_and_run):
        result = smc_pf.run_smc_pf(_smc_cfg(likelihood=likelihood), progress=False)
    loglik = result.design["loglik"].to_numpy()
    expected = np.exp(loglik - loglik.max())
    np.testing.assert_allclose(result.design["weight"], expected / expected.sum(), atol=1e-12)


def test_pointwise_loss_applies_the_missing_simulation_penalty():
    resid = pd.DataFrame({"resid": [1.0, 1000.0], "sigma": [1.0, 500.0], "weight": 1.0,
                          "missing_simulation": [False, True]})
    cfg = {"objective": {"missing_simulation_standardized_penalty": 50.0}}
    assert objective.pointwise_loss(resid, cfg).tolist() == [1.0, 2500.0]


def test_es_mda_does_not_use_the_synthetic_missing_value():
    frame = pd.DataFrame({"exp_id": "E", "treatment": 1, "dssat": ["A", "B"], "date": pd.NaT,
                          "obs": [1.0, 2.0], "sim": [1.5, 1002.0], "sigma": 0.1, "weight": 1.0,
                          "missing_simulation": [False, True]})
    result = ObjectiveResult(score=1.0, loglik=-1.0, residuals=frame, per_var={}, per_exp_var=pd.DataFrame())
    _, _, _, simulated = _obs_vectors([result])
    assert simulated[0, 0] == 1.5 and np.isnan(simulated[0, 1])


def test_history_matching_says_when_nothing_is_plausible():
    space, scorer = _history_problem(offset=100.0)
    with pytest.warns(RuntimeWarning, match="no candidate met the implausibility cutoff"):
        result = run_history_matching(_history_cfg(), scorer, space, progress=False)
    assert all(w["n_passed_cutoff"] == 0 and w["cutoff_used"] > 3.0 for w in result.waves)


def _history_cfg():
    return {"calibrator": {"seed": 1}, "method": {"bayesian": {"n": 20, "waves": 2}}}


def _history_problem(offset):
    space = mock_setup({})[0]

    def scorer(thetas):
        out = []
        for theta in thetas:
            resid = theta["P1"] - 5.0 + offset
            frame = pd.DataFrame({"resid": [resid], "sigma": [1.0]})
            out.append(ObjectiveResult(score=resid ** 2, loglik=-0.5 * resid ** 2, residuals=frame,
                                       per_var={}, per_exp_var=pd.DataFrame()))
        return out
    return space, scorer


# ---- samplers on a known posterior ----------------------------------------
def _normal_problem(step=None):
    """Two independent normals: P1 ~ N(4, 0.5), P2 ~ N(60, 5)."""
    space = mock_setup({})[0]
    if step is not None:
        space.step = np.array([step, step])

    def scorer(thetas):
        out = []
        for t in thetas:
            z = ((t["P1"] - 4.0) / 0.5) ** 2 + ((t["P2"] - 60.0) / 5.0) ** 2
            out.append(ObjectiveResult(score=z, loglik=-0.5 * z, residuals=pd.DataFrame({"resid": [0.0]}),
                                       per_var={}, per_exp_var=pd.DataFrame()))
        return out
    return space, scorer


def test_de_mc_split_update_recovers_a_known_posterior():
    from cropmodel_calibration.engines.dream import run_dream
    space, scorer = _normal_problem()
    cfg = {"calibrator": {"seed": 3}, "method": {"bayesian": {
        "n_chains": 8, "n_generations": 3000, "burn_in": 500}}}
    result = run_dream(cfg, scorer, space, progress=False)
    assert len(result.design) == 8 * 2500
    assert result.design["P1"].mean() == pytest.approx(4.0, abs=0.06)
    assert result.design["P1"].std() == pytest.approx(0.5, rel=0.1)
    assert result.design["P2"].std() == pytest.approx(5.0, rel=0.1)
    assert result.rhat < 1.05


def test_de_mc_split_partners_come_from_the_fixed_half():
    from cropmodel_calibration.engines.dream import run_dream
    space, scorer = _normal_problem()
    batches = []
    def spy(thetas):
        batches.append(len(thetas))
        return scorer(thetas)
    cfg = {"calibrator": {"seed": 3}, "method": {"bayesian": {"n_chains": 7, "n_generations": 2, "burn_in": 0}}}
    run_dream(cfg, spy, space, progress=False)
    assert batches == [7, 3, 4, 3, 4]
    batches.clear()
    cfg["method"]["bayesian"]["chain_update"] = "snapshot"
    run_dream(cfg, spy, space, progress=False)
    assert batches == [7, 7, 7]
    cfg["method"]["bayesian"]["chain_update"] = "other"
    with pytest.raises(ValueError, match="chain_update"):
        run_dream(cfg, spy, space, progress=False)


def test_mcmc_adapts_to_the_target_from_a_bad_start():
    from cropmodel_calibration.engines.mcmc import run_mcmc
    space, scorer = _normal_problem()
    cfg = {"calibrator": {"seed": 3}, "method": {"bayesian": {
        "n_walkers": 8, "n_steps": 3000, "burn_in": 1500, "proposal_scale": 1.0}}}
    result = run_mcmc(cfg, scorer, space, progress=False)
    kept = result.chain[result.chain["step"] >= 1500]
    moved = kept.groupby("walker")["P1"].apply(lambda x: (x.diff().dropna() != 0).mean()).mean()
    assert moved == pytest.approx(0.234, abs=0.06)


def test_smc_particles_are_prior_draws_on_the_writer_grid():
    cfg = _smc_cfg()
    cfg["method"]["bayesian"].update(n_particles=30, ess_frac=0.9)

    def setup(c):
        parts = list(mock_setup(c))
        parts[0].step = np.array([0.25, 5.0])
        table = parts[5].table
        table.loc[table["kind"] == "timeseries", "variable"] = "CWAD"      # several steps
        return tuple(parts)
    with patch("cropmodel_calibration.orchestrator._setup", side_effect=setup), \
            patch("cropmodel_calibration.runner.spawn_and_run", side_effect=mock_spawn_and_run):
        result = smc_pf.run_smc_pf(cfg, progress=False)
    assert len(result.design) == 30                       # no extra start-point particle
    assert any(entry["resampled"] for entry in result.ess_trace)
    np.testing.assert_allclose(result.design["P1"] / 0.25, np.round(result.design["P1"] / 0.25), atol=1e-9)
    np.testing.assert_allclose(result.design["P2"] / 5.0, np.round(result.design["P2"] / 5.0), atol=1e-9)


def test_glue_start_point_can_win_but_carries_no_weight():
    from cropmodel_calibration.engines.glue import run_glue
    design = pd.DataFrame({"a": [5.0, 1.0, 2.0], "score": [0.0, 1.0, 2.0], "loglik": [0.0, -0.5, -1.0]})
    cfg = {"method": {"bayesian": {"behavioural_quantile": 1.0}}}
    glue = run_glue(design, ["a"], cfg, has_start=True)
    assert glue.best_theta == {"a": 5.0}
    assert glue.design["weight"].tolist()[0] == 0.0 and glue.design["weight"].sum() == pytest.approx(1.0)
    assert glue.behavioural["a"].tolist() == [1.0, 2.0]
    assert run_glue(design, ["a"], cfg).design["weight"][0] > 0


# ---- objective options ----------------------------------------------------
def _scored(weighting, **options):
    # Per-variable mean squared errors of 4 (x) and 9 (y).
    resid = pd.DataFrame({"exp_id": "E", "user_var": ["x", "x", "y"], "obs": 0.0, "sim": [2.0, 2.0, 3.0],
                          "resid": [2.0, 2.0, 3.0], "sigma": 1.0, "weight": 1.0, "missing_simulation": False})
    cfg = {"objective": {"weighting": weighting, "weights": {"y": 2.0}, **options}}
    with patch.object(objective, "build_residuals", return_value=resid):
        return objective.score({}, None, cfg).score


def test_user_weighting_is_a_weighted_rmse():
    assert _scored("unified") == pytest.approx(4 + 2 * 9)
    assert _scored("user") == pytest.approx(2 + 2 * 3)
    assert _scored("user", score_metric="mse") == _scored("unified")


def test_missing_penalty_setting_reaches_scalar_outputs():
    from test_objective import CFG, _obs, _result
    result = _result(75.0, 1000.0, [5000.0, 8000.0])
    result.evaluate.loc[:, "sim"] = np.nan
    cfg = {**CFG, "objective": {**CFG["objective"], "missing_simulation_penalty": 7.0}}
    resid = objective.build_residuals({"E1": result}, _obs(), cfg)
    missing = resid[resid["missing_simulation"]]
    assert len(missing) and (missing["sim"] - missing["obs"]).tolist() == pytest.approx([7.0] * len(missing))


def test_placeholder_autocorrelation_time_is_announced():
    with pytest.warns(UserWarning, match="placeholder decorrelation time"):
        objective._autocorr_settings({"objective": {"obs_autocorr": True}})
