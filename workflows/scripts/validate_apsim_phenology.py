"""Separate phenology-parameter recovery with fixed growth and spatial holdout."""
import argparse,copy,dataclasses,json
from pathlib import Path
from cropmodel_runtime import RunSpec,run,run_grid
from cropmodel_calibration import calibrate,score

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('grid_config');p.add_argument('output');a=p.parse_args()
    out=Path(a.output).resolve();out.mkdir(parents=True,exist_ok=True);cache=out/'cache'
    tasks=[RunSpec(**s) for s in json.loads(Path(a.grid_config).read_text())['tasks'][:2]]
    tasks=[dataclasses.replace(s,theta={'rue':1.63}) for s in tasks]
    known=run_grid([dataclasses.replace(s,theta={'rue':1.63,'grain_fill_tt':575.}) for s in tasks],cache,2)
    assert all(r.status in ('success','cached') for r in known)
    obs=[dict(r,sigma=1.) for result in known for r in result.records if r['variable']=='harvest_doy']
    params=[dict(name='grain_fill_tt',lower=450,upper=650,start=450.)]
    fit=calibrate(tasks[:1],obs[:1],params,cache,method='lhs',n=8,seed=19)
    predicted=run(dataclasses.replace(tasks[1],theta={**tasks[1].theta,**fit['best_theta']}),cache)
    baseline=run(dataclasses.replace(tasks[1],theta={**tasks[1].theta,'grain_fill_tt':450.}),cache)
    validation_score=score([predicted],obs[1:]);baseline_score=score([baseline],obs[1:])
    assert validation_score<=3 and validation_score<baseline_score
    assert fit['best_theta']['grain_fill_tt']!=575.
    report={'purpose':'Synthetic phenology integration; harvest date has daily resolution',
      'truth_grain_fill_tt':575,'start_grain_fill_tt':450,'estimated_grain_fill_tt':fit['best_theta']['grain_fill_tt'],
      'training_harvest_error_days':fit['training_score'],'held_out_harvest_error_days':validation_score,
      'held_out_start_error_days':baseline_score,'growth_rue_fixed':1.63,'lhs_evaluations':len(fit['history'])}
    (out/'phenology-validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
