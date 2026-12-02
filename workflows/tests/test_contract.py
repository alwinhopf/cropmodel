import copy
import dataclasses
import json
from pathlib import Path
import sys
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
import pytest
from cropmodel_runtime import RunSpec, run, run_grid
from cropmodel_runtime.adapters import patch_apsim, _records
from cropmodel_calibration import calibrate, score, leave_one_site_out, parameter_space
from cropmodel_data import nasa_power, read_soil_csv, validate_weather, validate_soil, write_met, write_wth


@pytest.mark.parametrize('alias', ['apsim', 'apsim_ng', 'APSIM-NG', 'apsimx', 'apsim_next_generation'])
def test_platform_aliases_share_cache_and_execution(spec, tmp_path, alias):
    baseline = run(spec, tmp_path / 'cache')
    result = run(dataclasses.replace(spec, model=alias), tmp_path / 'cache')
    assert result.status == 'cached'
    assert result.records == baseline.records
    assert result.fingerprint == baseline.fingerprint


@pytest.fixture
def spec(tmp_path):
    template = tmp_path / 'template'
    template.mkdir()
    (template / 'test.apsimx').write_text(json.dumps({'Name': 'Simulations', 'gain': 2., 'cycles': 1, 'Children': []}))
    return RunSpec('apsim', 'site1', str(template), 'test.apsimx',
        [sys.executable, str(Path(__file__).with_name('fixture_model.py').resolve())],
        [dict(table='Daily', column='LAI', variable='lai', kind='daily', unit='m2/m2', date_column='Date', simulation_column='SimulationID', cycle_column='Cycle'),
         dict(table='Daily', column='Biomass', variable='biomass', kind='daily', unit='kg/ha', date_column='Date', simulation_column='SimulationID', cycle_column='Cycle'),
         dict(table='Seasonal', column='Yield', variable='yield', kind='seasonal', unit='kg/ha', simulation_column='SimulationID', cycle_column='Cycle')],
        parameters=[dict(name='gain', lower=0.5, upper=4., target={'node':'Simulations', 'property':'gain'})],
        metadata={'site_id': 'site1'}, timeout=5)


def observations(result):
    return [{**r, 'sigma': 1.} for r in result.records]


def test_roundtrip_and_cache(spec, tmp_path):
    a = run(spec, tmp_path / 'cache')
    assert a.status == 'success', a.message
    assert len(a.records) == 7
    b = run(spec, tmp_path / 'cache')
    assert b.status == 'cached' and b.records == a.records
    assert json.loads((Path(spec.template_dir) / spec.entrypoint).read_text())['gain'] == 2


def test_parameter_edit_and_input_immutability(spec, tmp_path):
    a = run(dataclasses.replace(spec, theta={'gain': 3}), tmp_path / 'cache')
    assert a.status == 'success', a.message
    assert a.records[-1]['value'] == 3000
    assert json.loads((Path(spec.template_dir) / spec.entrypoint).read_text())['gain'] == 2


@pytest.mark.parametrize('mode', ['error', 'empty', 'timeout'])
def test_failure_never_cached(spec, tmp_path, mode):
    spec.timeout = .1 if mode == 'timeout' else 5
    spec.options['overrides'] = [{'target': {'node': 'Simulations', 'property': 'fixture_mode'}, 'value': mode}]
    p = Path(spec.template_dir) / spec.entrypoint
    tree = json.loads(p.read_text()); tree['fixture_mode'] = 'success'; p.write_text(json.dumps(tree))
    a, b = run(spec, tmp_path / 'cache'), run(spec, tmp_path / 'cache')
    assert a.status == b.status == 'error'
    assert not list((tmp_path / 'cache').glob('*/result.json'))
    assert list((tmp_path / 'cache' / 'failed_attempts').iterdir())


def test_restart_after_failure(spec, tmp_path):
    p = Path(spec.template_dir) / spec.entrypoint
    tree = json.loads(p.read_text()); tree['fixture_mode'] = 'error'; p.write_text(json.dumps(tree))
    a = run(spec, tmp_path / 'cache'); assert a.status == 'error'
    tree['fixture_mode'] = 'success'; p.write_text(json.dumps(tree))
    b = run(spec, tmp_path / 'cache'); assert b.status == 'success'
    assert a.fingerprint != b.fingerprint


def test_cache_corruption_reruns(spec, tmp_path):
    a = run(spec, tmp_path / 'cache')
    result = Path(a.run_dir).parent / 'result.json'; result.write_text('{}')
    b = run(spec, tmp_path / 'cache'); assert b.status == 'success'


def test_concurrent_same_task(spec, tmp_path):
    with ThreadPoolExecutor(2) as pool:
        result = list(pool.map(lambda _: run(spec, tmp_path / 'cache'), range(2)))
    assert sorted(r.status for r in result) == ['cached', 'success']


def test_grid_failure_is_local(spec, tmp_path):
    bad = dataclasses.replace(spec, task_id='bad', entrypoint='../bad.apsimx')
    result = run_grid([bad, spec], tmp_path / 'cache', 2)
    assert [r.status for r in result] == ['error', 'success']


def test_rotation_preserves_cycles(spec, tmp_path):
    p = Path(spec.template_dir) / spec.entrypoint
    tree = json.loads(p.read_text()); tree['cycles'] = 2; p.write_text(json.dumps(tree))
    spec.options['continuous'] = True
    result = run(spec, tmp_path / 'cache')
    assert result.status == 'success', result.message
    assert len(result.records) == 14 and {r['cycle'] for r in result.records} == {'1', '2'}


def test_rotation_requires_cycle_mapping(spec, tmp_path):
    spec.options['continuous'] = True
    del spec.mappings[0]['cycle_column']
    assert run(spec, tmp_path / 'cache').status == 'error'


@pytest.mark.parametrize('theta', [{'gain': 50}, {'gain': float('nan')}, {'unknown': 1}])
def test_bad_parameters_fail_early(spec, tmp_path, theta):
    spec.theta = theta
    assert run(spec, tmp_path / 'cache').status == 'error'


def test_ambiguous_patch_fails():
    tree = {'Name': 'Root', 'Children': [{'Name': 'X', 'P': 1}, {'Name': 'X', 'P': 2}]}
    with pytest.raises(ValueError): patch_apsim(tree, {'node':'Root/X', 'property':'P'}, 3)


def test_missing_output_column_fails(spec, tmp_path):
    spec.mappings[0]['column'] = 'NotPresent'
    assert run(spec, tmp_path / 'cache').status == 'error'


def test_missing_observation_is_not_dropped(spec, tmp_path):
    result = run(spec, tmp_path / 'cache')
    obs = observations(result); obs[0]['date'] = '2099-01-01'
    assert np.isinf(score([result], obs))


def test_units_rejected(spec, tmp_path):
    result = run(spec, tmp_path / 'cache')
    obs = observations(result); obs[0]['unit'] = 'kg'
    with pytest.raises(ValueError): score([result], obs)


def test_duplicate_observations_rejected(spec, tmp_path):
    result = run(spec, tmp_path / 'cache'); obs = observations(result)
    with pytest.raises(ValueError): score([result], obs + obs[:1])


@pytest.mark.parametrize('method', ['lhs', 'diffevo'])
def test_shared_calibration_recovers_parameter(spec, tmp_path, method):
    truth = run(dataclasses.replace(spec, theta={'gain': 2}), tmp_path / 'cache')
    p = [dict(name='gain', lower=.5, upper=4., start=2.)]
    fit = calibrate([spec], observations(truth), p, tmp_path / 'cache', method=method, n=3, maxiter=12, popsize=5)
    assert abs(fit['best_theta']['gain'] - 2.) < .002
    assert fit['validation'] == 'not performed'


def test_holdout_requires_two_sites(spec, tmp_path):
    with pytest.raises(ValueError): leave_one_site_out([spec], [], [], tmp_path)


def test_site_holdout(spec, tmp_path):
    other = dataclasses.replace(spec, task_id='site2', metadata={'site_id':'site2'})
    results = run_grid([spec, other], tmp_path / 'cache', 2)
    obs = observations(results[0]) + observations(results[1])
    folds = leave_one_site_out([spec, other], obs, [dict(name='gain',lower=.5,upper=4.,start=2.)], tmp_path / 'cache', n=1)
    assert len(folds) == 2 and all(f['validation_score'] == 0 for f in folds)


def test_weather_leap_day(tmp_path):
    params = {p: {'20000228':v, '20000229':v, '20000301':v} for p,v in
              [('T2M_MAX',20),('T2M_MIN',10),('ALLSKY_SFC_SW_DWN',15),('PRECTOTCORR',0)]}
    df = nasa_power(0, 0, '2000-02-28', '2000-03-01', tmp_path, response={'properties':{'parameter':params}})
    assert len(df) == 3
    write_met(df, tmp_path/'test.met', 0, 0, tav=15, amp=10)
    write_wth(df, tmp_path/'test.WTH', 0, 0, tav=15, amp=10)
    assert '2000060' in (tmp_path/'test.WTH').read_text()


@pytest.mark.parametrize('case', ['missing', 'inverted', 'duplicate', 'gap', 'rain'])
def test_weather_rejects_invalid(case):
    df = pd.DataFrame({'date':pd.date_range('2000-01-01',periods=3), 'tmax_c':[20]*3,'tmin_c':[10]*3,'radiation_mj_m2':[15]*3,'rain_mm':[0]*3})
    if case=='missing': df.loc[1,'rain_mm']=np.nan
    if case=='inverted': df.loc[1,'tmin_c']=21
    if case=='duplicate': df.loc[1,'date']=df.loc[0,'date']
    if case=='gap': df=df.drop(index=1)
    if case=='rain': df.loc[1,'rain_mm']=-1
    with pytest.raises(ValueError): validate_weather(df)


def test_soil_bounds():
    df = pd.DataFrame({'top_mm':[0,100], 'bottom_mm':[100,200], 'bulk_density_g_cm3':[1.3]*2,
                       'll15':[.1]*2,'dul':[.2]*2,'sat':[.4]*2,'soc_percent':[1.]*2})
    validate_soil(df)
    df.loc[1,'top_mm']=110
    with pytest.raises(ValueError): validate_soil(df)


def test_cache_lock_recovers_after_owner_process_exits(tmp_path):
    import os, subprocess, time
    from cropmodel_runtime.core import _cache_lock
    marker=tmp_path/'ready';lock=tmp_path/'task.lck'
    script="from cropmodel_runtime.core import _cache_lock; from pathlib import Path; import sys,time\nwith _cache_lock(sys.argv[1],1):\n Path(sys.argv[2]).write_text('ready')\n time.sleep(30)\n"
    child=subprocess.Popen([sys.executable,'-c',script,str(lock),str(marker)])
    try:
        deadline=time.monotonic()+30
        while not marker.exists() and child.poll() is None and time.monotonic()<deadline:time.sleep(.02)
        assert marker.exists()
        with pytest.raises(TimeoutError):
            with _cache_lock(lock,.05):pass
        child.terminate();child.wait(timeout=10)
        with _cache_lock(lock,.1):pass
    finally:
        if child.poll() is None:child.kill();child.wait()


def test_nonfinite_timeout_rejected(spec,tmp_path):
    spec.timeout=float('nan')
    assert run(spec,tmp_path/'cache').status=='error'


def test_required_mapping_cannot_filter_every_row(spec,tmp_path):
    spec.mappings[0]['filter']={'SimulationID':999}
    result=run(spec,tmp_path/'cache')
    assert result.status=='error' and 'No rows matched' in result.message


def test_cache_cannot_be_nested_inside_template(spec):
    result=run(spec,Path(spec.template_dir)/'cache')
    assert result.status=='error' and 'outside' in result.message


def test_report_completeness(spec,tmp_path):
    spec.options['output_checks']=[dict(table='Daily',simulations=[1],rows=4)]
    result=run(spec,tmp_path/'cache')
    assert result.status=='error' and 'row count' in result.message


def test_missing_simulation_rejected(spec,tmp_path):
    spec.options['output_checks']=[dict(table='Daily',simulations=[1,2])]
    result=run(spec,tmp_path/'cache')
    assert result.status=='error' and 'Incomplete simulations' in result.message


def test_cpu_count_cannot_override_scheduler(spec,tmp_path):
    spec.options['args']=['--cpu-count=8']
    result=run(spec,tmp_path/'cache')
    assert result.status=='error' and 'worker count' in result.message


def test_error_messages_rejected_despite_reports(spec,tmp_path):
    import sqlite3
    from cropmodel_runtime.adapters import APSIMAdapter
    result=run(spec,tmp_path/'cache');assert result.status=='success'
    with sqlite3.connect(Path(result.run_dir)/'test.db') as c:
        c.execute('CREATE TABLE _Messages (MessageType INTEGER, Message TEXT)')
        c.execute("INSERT INTO _Messages VALUES (0, 'Simulation failed')")
    with pytest.raises(ValueError,match='simulation errors'):APSIMAdapter().collect(spec,Path(result.run_dir))


def test_soilgrids_current_depth_schema_and_missing_values(tmp_path):
    from cropmodel_data import soilgrids
    response={'properties':{'layers':[{'name':prop,'depths':[{'range':{'unit_depth':'cm','top_depth':0,'bottom_depth':5},'values':{'mean':None}}]} for prop in ('sand','clay','soc','bdod')]}}
    with pytest.raises(ValueError,match='missing data'):soilgrids(-27,151,tmp_path,response=response)


def test_staging_refuses_unmapped_soil_layers(tmp_path):
    from cropmodel_data import stage_apsim_inputs
    example=Path(__file__).resolve().parents[1]/'examples/apsim_wheat'
    soil=pd.read_csv(Path(__file__).resolve().parents[1]/'examples/apsim_grid/providers/r0c0-soil.csv')
    soil.loc[0,'bottom_mm']=149;soil.loc[1,'top_mm']=149
    weather=pd.DataFrame({'date':pd.date_range('2000-01-01',periods=2),'tmax_c':[20]*2,'tmin_c':[10]*2,'radiation_mj_m2':[15]*2,'rain_mm':[0]*2})
    with pytest.raises(ValueError,match='layers must match'):
        stage_apsim_inputs(example,'Wheat.apsimx',weather,soil,tmp_path/'out',latitude=-27,longitude=151,
            soil_path='Simulations/Simulation/Field/Soil',weather_path='Simulations/Simulation/Weather',tav=15,amp=10)
    assert not (tmp_path/'out').exists()


@pytest.mark.parametrize('pending_wal', [False, True])
def test_apsim_wal_output_without_shared_memory(spec, tmp_path, pending_wal):
    """Read finished WAL output, including committed rows still in its journal."""
    import shutil
    import sqlite3
    from cropmodel_runtime.adapters import APSIMAdapter

    result = run(spec, tmp_path / 'cache')
    assert result.status == 'success', result.message
    source = Path(result.run_dir) / 'test.db'
    work = tmp_path / 'finished output #1'
    work.mkdir()
    connection = sqlite3.connect(source)
    try:
        assert connection.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
        connection.execute('UPDATE Daily SET LAI=7')
        connection.commit()
        if not pending_wal:
            connection.close()  # Checkpoint rows into the main database.
        shutil.copy2(source, work / 'test.db')
        if pending_wal:
            shutil.copy2(str(source) + '-wal', work / 'test.db-wal')
        assert not (work / 'test.db-shm').exists()
        records = APSIMAdapter().collect(spec, work)
        assert len(records) == len(result.records)
        assert all(r['value'] == 7 for r in records if r['variable'] == 'lai')
    finally:
        connection.close()


@pytest.mark.parametrize('engine', ['smc_pf','mcmc','es_mda','history'])
def test_task_adapter_uses_full_shared_estimator_registry(spec, tmp_path, engine):
    obs = observations(run(spec, tmp_path/'cache'))
    fit = calibrate(specs=[spec], observations=obs,
        parameters=[{'name':'gain','lower':.5,'upper':4,'start':2}],
        cache_dir=tmp_path/'cache', method=engine, n=4,
        engine_options={'bayesian': {'n_particles':4,'n_steps':2,'n_walkers':4,
            'burn_in':0,'ensemble_size':4,'iterations':1,'waves':1,'n':4}})
    assert np.isfinite(fit['training_score'])
    predictions = run(dataclasses.replace(spec,theta=fit['best_theta']),tmp_path/'cache')
    assert fit['training_score'] == pytest.approx(score([predictions],obs))


def test_task_calibration_maps_neutral_variables_and_serializes_diagnostics(spec, tmp_path, caplog):
    from cropmodel_runtime.rpc import clean
    obs = observations(run(spec, tmp_path/'cache'))
    fit = calibrate([spec], obs, [{'name':'gain','lower':.5,'upper':4,'start':2}],
                    tmp_path/'cache', n=3)
    assert fit['training_score'] == 0
    assert 'IGNORED when scoring' not in caplog.text
    decoded = json.loads(json.dumps(clean(fit), allow_nan=False))
    assert decoded['best_theta'] == fit['best_theta']
    assert decoded['extras']  # Rich shared diagnostics survive JSON conversion.
