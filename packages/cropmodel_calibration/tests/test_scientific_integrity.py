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
