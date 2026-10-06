"""Analytical and defensive contracts for the uncoupled update prototypes."""
import numpy as np
import pytest
from cropmodel_calibration.engines.enkf import EnsembleKalmanFilter
from cropmodel_calibration.engines.forcing import ForcingAssimilator


def config(inflation=1.0, n=50):
    return {'calibrator': {'seed': 31}, 'assimilation': {'enkf': {
        'n_ensemble': n, 'inflation': inflation, 'state_variables': ['LAID', 'CWAD']}}}


@pytest.mark.parametrize('inflation', [1.0, 1.5])
def test_exact_observation_collapses_observed_state_without_overshoot(inflation):
    prior = np.array([[1., 10.], [2., 20.], [3., 30.]])
    before = prior.copy()
    updated = EnsembleKalmanFilter(config(inflation, n=3)).assimilate(prior, 'LAID', 4., 0.)
    np.testing.assert_allclose(updated, np.tile([4., 40.], (3, 1)), atol=1e-12)
    np.testing.assert_array_equal(prior, before)


def test_noisy_scalar_update_matches_analytical_posterior_moments():
    x = np.random.default_rng(71).normal(0, 2, 20000)
    prior = np.column_stack([x, 10*x])
    updated = EnsembleKalmanFilter(config(1.5)).assimilate(prior, 'LAID', 3., 1.)
    variance = np.var(x, ddof=1) * 1.5**2
    gain = variance / (variance + 1.)
    assert updated[:, 0].mean() == pytest.approx(x.mean() + gain*(3-x.mean()), abs=.03)
    assert updated[:, 0].var(ddof=1) == pytest.approx(variance/(variance+1), abs=.03)


@pytest.mark.parametrize('states,obs,sigma', [
    ([[1., 2.]], 3., .1), ([[1., np.nan], [2., 3.]], 3., .1),
    ([[1.], [2.]], 3., .1), ([[1., 2.], [2., 3.]], np.nan, .1),
    ([[1., 2.], [2., 3.]], 3., -1.),
])
def test_enkf_rejects_invalid_input(states, obs, sigma):
    with pytest.raises(ValueError):
        EnsembleKalmanFilter(config()).assimilate(np.array(states), 'LAID', obs, sigma)


def test_unknown_variable_and_zero_spread_are_unchanged():
    states = np.ones((3, 2))
    engine = EnsembleKalmanFilter(config())
    np.testing.assert_array_equal(engine.assimilate(states, 'unknown', 2., .1), states)
    np.testing.assert_array_equal(engine.assimilate(states, 'LAID', 2., 0.), states)


@pytest.mark.parametrize('confidence', [-.1, 1.1, np.nan, np.inf])
def test_forcing_rejects_invalid_confidence(confidence):
    with pytest.raises(ValueError):
        ForcingAssimilator({}).apply({'LAID': 1.}, {'variable': 'LAID', 'value': 2., 'confidence': confidence})


def test_forcing_threshold_smoothing_and_input_immutability():
    state = {'LAID': 1., 'CWAD': 20.}
    engine = ForcingAssimilator({'assimilation': {'forcing': {'min_confidence': .8}}})
    assert engine.apply(state, {'variable': 'LAID', 'value': 3., 'confidence': .79}) == state
    assert engine.apply(state, {'variable': 'LAID', 'value': 3., 'confidence': .8}) == pytest.approx({'LAID': 2.6, 'CWAD': 20.})
    assert state == {'LAID': 1., 'CWAD': 20.}


def test_both_model_platforms_keep_uncoupled_modes_gated():
    from cropmodel_calibration.orchestrator import assimilate
    for platform in ['dssat', 'apsim_ng']:
        for mode in ['enkf', 'forcing']:
            with pytest.raises(NotImplementedError, match='UNCOUPLED'):
                assimilate({'model': {'platform': platform}, 'assimilation': {'mode': mode}}, progress=False)


@pytest.mark.parametrize('mode', ['enkf', 'forcing'])
def test_enabled_prototype_orders_observations_and_ignores_undated_rows(monkeypatch, mode):
    from types import SimpleNamespace
    import pandas as pd
    from cropmodel_calibration import orchestrator
    table = pd.DataFrame({'date': pd.to_datetime(['2020-06-02', None, '2020-06-01']),
                          'variable': ['LAID']*3, 'value': [4., 100., 2.],
                          'sigma': [.1]*3, 'weight': [1.]*3})
    before = table.copy(deep=True)
    obs = SimpleNamespace(table=table)
    # Isolate the prototype orchestration from physical model setup. These modes
    # have no forecast/restart step, so this is deliberately not a coupled test.
    monkeypatch.setattr(orchestrator, '_setup', lambda cfg: (None, None, None, None, None, obs, None, None))
    cfg = config()
    cfg['assimilation'].update(mode=mode, allow_uncoupled=True)
    cfg['engine'] = {'timeseries_outputs': {'LAID': 'LAID'}}
    got = orchestrator.assimilate(cfg, progress=False)
    history = got['filter_history' if mode == 'enkf' else 'state_history']
    assert len(history) == 2
    assert history[0]['date'] < history[1]['date']
    if mode == 'forcing':
        assert got['final_state'] == {'LAID': 4.}
    else:
        assert np.isfinite(got['final_ensemble_mean']).all()
    pd.testing.assert_frame_equal(table, before)
