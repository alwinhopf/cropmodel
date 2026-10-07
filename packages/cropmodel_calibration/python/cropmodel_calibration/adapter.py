"""RunSpec execution plugged into the canonical calibration pipeline.

Simulation/treatment/cycle identities become distinct calibration units. This
preserves rotations and multi-simulation reports without collapsing observations.
"""
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from cropmodel_runtime import RunSpec, run
from cropmodel_runtime.core import _fingerprint
from cropmodel_calibration.observations import Observations
from cropmodel_calibration.spawn import SpawnResult, _effective_theta


def identity(row):
    return tuple(str(row.get(key, '1')) for key in ('simulation', 'treatment', 'cycle'))


def normalized(rows, identities):
    records = []
    for row in rows:
        key = identity(row)
        # Extra unobserved cycles remain separate and are not scored by accident.
        if key not in identities:
            continue
        records.append({**row, 'exp_id': str(row['task_id']),
                        'treatment': identities[key],
                        'kind': 'timeseries' if row['kind'] == 'daily' else 'scalar',
                        'date': pd.to_datetime(row.get('date'), errors='coerce')})
    return pd.DataFrame(records)


class RuntimeAdapter:
    name = 'runtime'

    def setup(self, cfg):
        block = cfg['runtime']
        specs = [RunSpec(**s) for s in block['specs']]
        for spec in specs:
            spec.validate()
        observations = []
        units = {}
        for spec in specs:
            selected = [o for o in block['observations'] if o['task_id'] == spec.task_id]
            identities = {key: i + 1 for i, key in enumerate(sorted({identity(o) for o in selected}))}
            units[spec.task_id] = list(identities.values())
            observations.extend(normalized(selected, identities).to_dict('records'))
        return SimpleNamespace(model={'platform': self.name}, executable=Path(specs[0].command[0]),
                               observations=Observations(pd.DataFrame(observations)),
                               experiments=[s.task_id for s in specs], units=units)

    def run(self, theta, *, exp_id, cfg, param_specs, treatments=None, **kwargs):
        block = cfg['runtime']
        spec = next(RunSpec(**s) for s in block['specs'] if s['task_id'] == exp_id)
        effective = _effective_theta(theta, param_specs, exp_id, None)
        # Apply fixed/staged start values as well as sampled values.
        values = {s.get('base_name', s['name']): effective.get(s['name'], effective.get(s.get('base_name', s['name']), s.get('start')))
                  for s in param_specs if s.get('exp_id', exp_id) == exp_id}
        values = {k: v for k, v in values.items() if v is not None}
        result = run(replace(spec, theta={**spec.theta, **values}), block['cache_dir'])
        selected = [o for o in block['observations'] if o['task_id'] == exp_id]
        identities = {key: i + 1 for i, key in enumerate(sorted({identity(o) for o in selected}))}
        simulated = normalized(result.records, identities)
        if not simulated.empty and treatments is not None:
            simulated = simulated[simulated.treatment.isin(treatments)]
        return SpawnResult(result.status, Path(result.run_dir), theta,
                           simulated=simulated, message=result.message,
                           effective_theta=values)

    def residuals(self, results, observations, cfg):
        from cropmodel_calibration.neutral_objective import _adapter_residuals
        return _adapter_residuals(results, observations, cfg)

    def fingerprint(self, cfg, setup):
        return {s['task_id']: _fingerprint(RunSpec(**s))[1] for s in cfg['runtime']['specs']}

    def collect_outputs(self, result, output_files=None):
        from cropmodel_calibration.adapters.apsim import neutral_output_tables
        return neutral_output_tables(result, output_files)
