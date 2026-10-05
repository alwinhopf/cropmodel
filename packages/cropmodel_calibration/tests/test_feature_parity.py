"""Both model adapters use the shared estimator, forecast, and analysis contracts."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from test_apsim_adapter import _cfg
from cropmodel_calibration.adapters.apsim import APSIMAdapter, parse_reports
from cropmodel_calibration.objective import build_residuals
from cropmodel_calibration.orchestrator import calibrate
from cropmodel_calibration.forecast import forecast_lai
from cropmodel_calibration.impact import run_impact_atlas


@pytest.mark.parametrize('engine', ['glue', 'smc_pf', 'mcmc', 'dream', 'es_mda', 'bayesopt', 'abc_smc', 'history'])
def test_apsim_supports_every_shared_bayesian_estimator(tmp_path, engine):
    cfg = _cfg(tmp_path)
    cfg['calibrator']['num_cores'] = 1
    cfg['method']['sample'] = {'engine': 'lhs', 'n': 4}
    cfg['method']['bayesian'] = {'engine': engine, 'n_particles': 4, 'n_steps': 2,
        'n_chains': 6, 'n_walkers': 4, 'n_generations': 2, 'burn_in': 0,
        'ensemble_size': 4, 'iterations': 1, 'n_init': 4, 'n_iter': 1,
        'batch_size': 1, 'waves': 1, 'n': 4, 'oversample': 1, 'min_accept': 1}
    result = calibrate(cfg, progress=False)
    assert np.isfinite(result.best.score)
    assert 1 <= result.best_theta['rate'] <= 3
    assert not result.best.residuals['missing_simulation'].any()


def test_apsim_forecast_uses_normalized_daily_report(tmp_path):
    cfg = _cfg(tmp_path)
    cfg['forecast'] = {'n_ensemble': 1, 'anchor_continuity': False, 'treatment': 1}
    result = calibrate(cfg, progress=False)
    forecast = forecast_lai(cfg, result, variable='LAI')['E1']
    assert forecast['date'].dt.strftime('%Y-%m-%d').tolist() == ['2000-01-01', '2000-01-02']
    assert forecast['p50'].notna().all()


def test_apsim_impact_atlas_runs_bounded_target_sweeps(tmp_path):
    cfg = _cfg(tmp_path)
    result = run_impact_atlas(cfg, output_dir=tmp_path/'atlas', progress=False)
    assert set(result.run_manifest.status) == {'success'}
    assert len(result.run_manifest) == 3
    assert not result.output_effects.empty


def test_neutral_scoring_handles_late_dates_units_and_duplicates(tmp_path):
    cfg = _cfg(tmp_path)
    obs = cfg['source']['table'].iloc[:1].copy()
    obs['date'] = pd.Timestamp('2000-01-03')
    simulated = pd.DataFrame([{'exp_id':'E1', 'treatment':1, 'variable':'LAI',
        'kind':'timeseries', 'date':pd.Timestamp('2000-01-02'), 'value':4, 'unit':'m2/m2'}])
    results = {'E1': SimpleNamespace(simulated=simulated)}
    assert build_residuals(results, obs, cfg).missing_simulation.all()
    cfg['objective']['timeseries_after_simulation_policy'] = 'carry_forward'
    assert build_residuals(results, obs, cfg).sim.tolist() == [4]
    obs['unit'] = 'kg/ha'
    with pytest.raises(ValueError, match='Unit mismatch'): build_residuals(results, obs, cfg)
    obs['unit'] = 'm2/m2'
    obs['date'] = pd.Timestamp('2000-01-02')
    results['E1'].simulated = pd.concat([simulated, simulated], ignore_index=True)
    with pytest.raises(ValueError, match='Ambiguous'): build_residuals(results, obs, cfg)


def test_native_apsim_sqlite_fallback(tmp_path):
    import sqlite3
    with sqlite3.connect(tmp_path/'candidate.db') as conn:
        pd.DataFrame({'Date':['2000-01-02'], 'LAI':[4]}).to_sql('Daily', conn, index=False)
        pd.DataFrame({'Yield':[20]}).to_sql('Final', conn, index=False)
    cfg = _cfg(tmp_path)
    rows, tables = parse_reports(tmp_path, 'candidate', cfg, 'E1', [1])
    assert set(tables) == {'Daily', 'Final'}
    assert sorted(rows.value.tolist()) == [4, 20]


def test_apsim_ingests_the_shared_observation_source_adapters(tmp_path):
    cfg = _cfg(tmp_path)
    observations = tmp_path/'uav.csv'
    pd.DataFrame([{'exp_id':'E1','treatment':1,'variable':'LAID',
                   'date':'2000-01-02','value':4}]).to_csv(observations, index=False)
    cfg['source'] = {}
    cfg['observation_sources'] = {'uav_multispectral': {'active':True, 'data_path':str(observations)}}
    cfg['engine']['timeseries_outputs'] = {'LAID':'LAI'}
    setup = APSIMAdapter().setup(cfg)
    assert len(setup.observations.table) == 1
    assert setup.observations.table.variable.tolist() == ['LAID']
    assert setup.observations.table.value.tolist() == [4]


@pytest.mark.parametrize('engine', ['nelder_mead', 'diffevo', 'cmaes', 'surrogate', 'nsga2'])
def test_apsim_shared_optimizers_surrogate_and_pareto(tmp_path, engine):
    cfg = _cfg(tmp_path)
    cfg['calibrator']['num_cores'] = 1
    if engine == 'surrogate':
        cfg['method']['surrogate'] = {'active':True, 'engine':'gp', 'n_train':4, 'n_candidates':12, 'top_k':1}
    elif engine == 'nsga2':
        cfg['method']['multiobjective'] = {'engine':'nsga2','pop_size':4,'n_gen':1}
    else:
        cfg['method']['bayesian'] = {'engine':'none'}
        cfg['method']['optimizer'] = {'engine':engine,'maxiter':1,'popsize':4}
    result = calibrate(cfg, progress=False)
    assert np.isfinite(result.best.score)
    assert 1 <= result.best_theta['rate'] <= 3
    if engine == 'nsga2': assert result.nsga2 is not None
