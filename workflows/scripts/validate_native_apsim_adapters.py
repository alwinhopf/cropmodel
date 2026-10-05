"""Validate native Python/R calibration adapters against a real APSIM baseline.

Observations are synthetic. This checks fixed-design selection, parameter effects,
record parity, command-array launching and cache replay, not field accuracy.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

import pandas as pd
from cropmodel_calibration.adapters.apsim import resolve_apsim_executable, spawn_and_run_apsim
from cropmodel_calibration.orchestrator import calibrate_fixed_design


def validate(engine, baseline, output, rscript):
    root = Path(__file__).resolve().parents[1]
    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    command = json.loads((Path(engine) / 'command.json').read_text())
    cfg = {
        'model': {'platform': 'apsim_ng'},
        'apsim': {'command': command,
                  'experiments': {'E1': {'file': str(root / 'examples/apsim_wheat/Wheat.apsimx'), 'units': [1]}},
                  'reports': {
                      'timeseries': {'table': 'Daily', 'date_column': 'Date',
                                     'variables': {'LAI': 'LAI', 'Biomass': 'Biomass', 'Zadok': 'Zadok'},
                                     'units': {'LAI':'m2/m2', 'Biomass':'kg/ha', 'Zadok':'1'}},
                      'scalar': {'table': 'Seasonal',
                                 'variables': {v: v for v in ('Yield', 'Biomass', 'Zadok', 'HarvestDOY')},
                                 'units': {'Yield':'kg/ha', 'Biomass':'kg/ha', 'Zadok':'1', 'HarvestDOY':'d'}}}},
        'calibrator': {'name': 'native-apsim-validation', 'workdir': str(out / 'python-work'),
                       'results_dir': str(out / 'python-results'), 'figures_dir': str(out / 'figures'),
                       'num_cores': 2, 'cache_spawns': True, 'cache_evaluations': False, 'keep_run_dirs': True},
        'execution': {'backend': 'native'}, 'experiments': ['E1'],
        'engine': {'timeseries_outputs': {'LAI': 'LAI', 'biomass': 'Biomass', 'stage': 'Zadok'},
                   'scalar_outputs': {'grain_yield': 'Yield', 'biomass': 'Biomass',
                                      'stage': 'Zadok', 'harvest_day': 'HarvestDOY'}},
        'parameters': {'model_parameter': {'rue': {'name': 'rue', 'group': 'model_parameter',
                        'active': True, 'min': 1.2, 'max': 1.8, 'start': 1.5,
                        'apsim_path': '[Wheat].Leaf.Photosynthesis.RUE.FixedValue'}}},
        'objective': {'weighting': 'sigma', 'error_model': {}, 'missing_simulation_policy': 'reject',
                      'likelihood': {'type': 'gaussian'}},
        'method': {'preset': 'C', 'sample': {'engine': 'grid', 'n': 3},
                   'bayesian': {'engine': 'glue', 'behavioural_quantile': .5},
                   'validation': {'scheme': 'none'}},
        'gating': {'cultivar': 'free', 'ecotype': 'gated', 'species': 'blocked'},
    }
    spec = cfg['parameters']['model_parameter']['rue']
    kwargs = dict(exp_id='E1', cfg=cfg, crop={'platform': 'apsim_ng'}, param_specs=[spec],
                  run_root=Path(cfg['calibrator']['workdir']), treatments=[1], exe=resolve_apsim_executable(cfg))
    result = spawn_and_run_apsim({'rue': 1.5}, **kwargs)
    assert result.status in ('success', 'cached'), result.message
    assert spawn_and_run_apsim({'rue': 1.5}, **kwargs).status == 'cached'
    frame = result.simulated
    def records(df):
        return {(row.kind, row.variable, str(row.date)[:10] if row.kind == 'timeseries' else None): float(row.value)
                for row in df.itertuples()}
    native = records(frame)
    names = {'lai': 'LAI', 'biomass': 'Biomass', 'zadok': 'Zadok', 'yield': 'Yield', 'harvest_doy': 'HarvestDOY'}
    oracle = {('timeseries' if r['kind'] == 'daily' else 'scalar', names[r['variable']], r['date']): r['value']
              for r in json.loads((Path(baseline) / 'apsim-baseline.json').read_text())}
    assert native.keys() == oracle.keys()
    assert all(abs(native[k] - oracle[k]) < 1e-8 for k in native)
    obs = frame[(frame.kind == 'scalar') | (frame.date.dt.strftime('%m-%d').isin(['07-15', '08-15', '09-15']))].copy()
    obs['sigma'] = 1.
    obs['weight'] = 1.
    obs_file = out / 'observations.csv'
    obs.to_csv(obs_file, index=False)
    cfg['source'] = {'observations': str(obs_file)}
    fit = calibrate_fixed_design(cfg, pd.DataFrame({'rue': [1.2, 1.5, 1.8]}), progress=False)
    assert fit.best_theta == {'rue': 1.5} and fit.best.score < 1e-12
    assert fit.design['score'].max() > 0
    frame.to_csv(out / 'python-records.csv', index=False)
    cfg['calibrator'].update(workdir=str(out / 'r-work'), results_dir=str(out / 'r-results'))
    (out / 'config.json').write_text(json.dumps(cfg, indent=2))
    r = shutil.which(str(rscript))
    if not r:
        raise RuntimeError('Rscript is required for native adapter parity.')
    with (out / 'r-native.log').open('w') as log:
        subprocess.run([r, '--vanilla', str(root / 'scripts/validate_native_apsim_adapters.R'), str(out)],
                       check=True, stdout=log, stderr=subprocess.STDOUT)
    report = {'passed': True, 'purpose': __doc__.strip(), 'records': len(native),
              'python_best_theta': fit.best_theta, 'python_best_score': fit.best.score,
              'r': json.loads((out / 'r-native.json').read_text()), 'command': command}
    (out / 'native-adapters.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('engine', type=Path)
    p.add_argument('baseline', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--rscript', default='Rscript')
    a = p.parse_args()
    validate(a.engine, a.baseline, a.output, a.rscript)
