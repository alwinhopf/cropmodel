"""Shared calibration over normalized predictions, preserving the legacy package."""
from dataclasses import replace
from pathlib import Path
import math
import numpy as np
import pandas as pd
from cropmodel_runtime import run_grid
from cropmodel_calibration.spaces import ParameterSpace
from cropmodel_calibration.samplers import sample
from cropmodel_calibration.engines.optimizers import run_optimizer

KEY = ['task_id', 'simulation', 'treatment', 'cycle', 'kind', 'date', 'variable']


def parameter_space(parameters):
    if not parameters or len({p['name'] for p in parameters}) != len(parameters):
        raise ValueError('Nonempty uniquely named parameters required')
    low = np.array([p['lower'] for p in parameters], dtype=float)
    high = np.array([p['upper'] for p in parameters], dtype=float)
    start = np.array([p.get('start', (p['lower'] + p['upper']) / 2) for p in parameters], dtype=float)
    if not np.isfinite(np.r_[low, high, start]).all() or np.any(low >= high) or np.any(start < low) or np.any(start > high):
        raise ValueError('Invalid parameter bounds or starts')
    steps = np.array([p.get('step', np.nan) for p in parameters])
    if any('step' in p and (not math.isfinite(p['step']) or p['step'] <= 0) for p in parameters):
        raise ValueError('Parameter step must be positive')
    space = ParameterSpace([p['name'] for p in parameters], low, high, start, parameters, steps)
    lo, hi = space._writable_bounds()
    if np.any(lo > hi):
        raise ValueError('No writable value inside parameter bounds')
    return space


def _index(rows):
    out = {}
    for row in rows:
        key = tuple('' if row.get(k) is None else str(row.get(k)) for k in KEY)
        if key in out:
            raise ValueError(f'Duplicate observation/prediction identity: {key}')
        out[key] = row
    return out


def score(results, observations):
    """Weighted standardized RMSE; failures/missing required predictions => infinity.

    No observation is silently dropped. Observation replicates must be aggregated
    explicitly by the caller with corresponding measurement uncertainty.
    """
    obs = _index(observations)
    if not obs:
        raise ValueError('No observations supplied')
    if any(r.status not in ('success', 'cached') for r in results):
        return float('inf')
    pred = _index([row for r in results for row in r.records])
    numerator, denominator = 0., 0.
    for key, o in obs.items():
        sigma, weight = float(o['sigma']), float(o.get('weight', 1))
        observed = float(o['value'])
        if not all(math.isfinite(x) for x in (sigma, weight, observed)) or sigma <= 0 or weight <= 0:
            raise ValueError('Observations require finite values and positive sigma/weight')
        s = pred.get(key)
        if s is None or s['value'] is None:
            return float('inf')
        if s['unit'] != o['unit']:
            raise ValueError(f'Unit mismatch for {o["variable"]}: {s["unit"]} versus {o["unit"]}')
        predicted = float(s['value'])
        if not math.isfinite(predicted):
            return float('inf')
        numerator += weight * ((predicted - observed) / sigma) ** 2
        denominator += weight
    return math.sqrt(numerator / denominator)


def calibrate(specs, observations, parameters, cache_dir, *, method='lhs', n=20,
              seed=42, workers=1, maxiter=20, popsize=8, engine_options=None):
    space = parameter_space(parameters)
    if n < 1 or workers < 1 or maxiter < 1 or popsize < 1:
        raise ValueError('Run counts must be positive')
    ids = {s.task_id for s in specs}
    if not specs or len(ids) != len(specs) or any(o['task_id'] not in ids for o in observations):
        raise ValueError('Observations must refer to supplied simulation tasks')
    _index(observations)
    for observation in observations:
        numeric = [float(observation[k]) for k in ('value', 'sigma')]
        weight = float(observation.get('weight', 1))
        if not all(math.isfinite(v) for v in [*numeric, weight]) or numeric[1] <= 0 or weight <= 0 or not observation.get('unit'):
            raise ValueError('Observations require finite values, positive sigma/weight, and explicit units')
    for spec in specs:
        available = {p['name']: p for p in spec.parameters}
        for p in parameters:
            if p['name'] not in available:
                raise ValueError(f'Parameter {p["name"]} is not configured for task {spec.task_id}')
            target = available[p['name']]
            if p['lower'] < target['lower'] or p['upper'] > target['upper']:
                raise ValueError('Search bounds exceed adapter parameter bounds')
    from dataclasses import asdict
    from cropmodel_calibration.config import DEFAULTS, _deep_merge, BAYES_ENGINES, OPTIMIZER_ENGINES
    from cropmodel_calibration.orchestrator import calibrate as core_calibrate
    methods = {'preset': 'CUSTOM', 'sample': {'engine': 'lhs', 'n': n}}
    if method in {'lhs', 'sobol', 'montecarlo', 'grid'}:
        methods['sample']['engine'] = method
        methods['bayesian'] = {'engine': 'glue'}
    elif method in OPTIMIZER_ENGINES - {'none', ''}:
        methods.update(bayesian={'engine': 'none'}, optimizer={'engine': method, 'maxiter': maxiter, 'popsize': popsize})
    elif method in BAYES_ENGINES - {'none', ''}:
        methods['bayesian'] = {'engine': method}
    elif method == 'surrogate':
        methods.update(surrogate={'active': True, 'engine': 'gp'})
    elif method == 'nsga2':
        methods.update(bayesian={'engine': 'glue'}, multiobjective={'engine': 'nsga2'})
    else:
        raise ValueError(f'Unknown shared calibration engine: {method}')
    methods = _deep_merge(methods, engine_options or {})
    declared = {}
    for p in parameters:
        declared[p['name']] = {**p, 'min': p['lower'], 'max': p['upper'],
                               'start': p.get('start', (p['lower'] + p['upper']) / 2), 'active': True}
    cfg = _deep_merge(DEFAULTS, {
        'model': {'platform': 'runtime'},
        'calibrator': {'name': 'calibration', 'workdir': str(Path(cache_dir).resolve() / 'objectives'),
                       'num_cores': workers, 'seed': seed},
        'parameters': {'model_parameter': declared}, 'experiments': [s.task_id for s in specs],
        'engine': {'timeseries_outputs': {o['variable']: o['variable'] for o in observations if o['kind'] == 'daily'},
                   'scalar_outputs': {o['variable']: o['variable'] for o in observations if o['kind'] != 'daily'}},
        'objective': {'weighting': 'sigma', 'missing_simulation_policy': 'reject'},
        'method': methods, 'runtime': {'specs': [asdict(s) for s in specs],
                                    'observations': observations, 'cache_dir': str(Path(cache_dir).resolve())},
    })
    fitted = core_calibrate(cfg, progress=False)
    value = fitted.best.score
    if not math.isfinite(value):
        raise RuntimeError('No complete valid calibration candidate; inspect failed run artifacts')
    denominator = sum(float(o.get('weight', 1)) for o in observations)
    to_rmse = lambda chi_square: math.sqrt(float(chi_square) / denominator)
    # Retain the RunSpec API result while exposing the complete shared result.
    history = [{'theta': {name: float(row[name]) for name in fitted.space.names},
                'score': to_rmse(row['score']), 'failed_tasks': []}
               for _, row in fitted.design.iterrows()]
    return {'best_theta': fitted.best_theta, 'training_score': to_rmse(value), 'method': method,
            'seed': seed, 'history': history, 'validation': 'not performed',
            'extras': fitted.extras}


def leave_one_site_out(specs, observations, parameters, cache_dir, **kwargs):
    sites = sorted({s.metadata['site_id'] for s in specs})
    if len(sites) < 2:
        raise ValueError('At least two independent sites are required for site holdout')
    folds = []
    for site in sites:
        train = [s for s in specs if s.metadata['site_id'] != site]
        test = [s for s in specs if s.metadata['site_id'] == site]
        train_ids, test_ids = {s.task_id for s in train}, {s.task_id for s in test}
        fit = calibrate(train, [o for o in observations if o['task_id'] in train_ids], parameters, cache_dir, **kwargs)
        results = run_grid([replace(s, theta={**s.theta, **fit['best_theta']}) for s in test], cache_dir, kwargs.get('workers', 1))
        folds.append({'held_out_site': site, 'best_theta': fit['best_theta'],
                      'training_score': fit['training_score'],
                      'validation_score': score(results, [o for o in observations if o['task_id'] in test_ids])})
    return folds
