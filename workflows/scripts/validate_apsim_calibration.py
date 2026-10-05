"""Real APSIM parameter recovery, held-out cells/year, and site cross-validation.
All observations are synthetic model outputs; this is integration validation.
"""
import argparse,copy,dataclasses,json,math
from pathlib import Path
from cropmodel_runtime import RunSpec,run,run_grid
from cropmodel_calibration import calibrate,score,leave_one_site_out


def observations(result):
    keep=[]
    for r in result.records:
        if r['variable'] not in ('lai','biomass','yield'):continue
        if r['kind']=='daily' and r['date'][5:] not in ('07-15','08-15','09-15'):continue
        keep.append(dict(r,sigma=.1 if r['variable']=='lai' else 150.))
    return keep


def validate(grid_config,output):
    out=Path(output).resolve();out.mkdir(parents=True,exist_ok=True)
    cfg=json.loads(Path(grid_config).read_text());specs=[RunSpec(**s) for s in cfg['tasks']]
    truth=1.63;start=1.3;params=[dict(name='rue',lower=1.2,upper=1.8,start=start)]
    cache=out/'cache'
    known=run_grid([dataclasses.replace(s,theta={'rue':truth}) for s in specs],cache,4)
    assert all(r.status in ('success','cached') for r in known),[(r.task_id,r.message) for r in known]
    obs=[o for r in known for o in observations(r)]
    baseline=run_grid([dataclasses.replace(s,theta={'rue':start}) for s in specs],cache,4)
    baseline_score=score(baseline,obs)
    train=[specs[0]];train_obs=[o for o in obs if o['task_id']==specs[0].task_id]
    fit=calibrate(train,train_obs,params,cache,method='diffevo',maxiter=10,popsize=5,seed=21)
    fitted=fit['best_theta']['rue'];assert abs(fitted-truth)<.005,fit
    assert start != truth
    n_eval = int(fit['extras']['n_eval'])
    assert n_eval > 1 and len(fit['extras']['optimizer_history']) == n_eval
    predicted=run_grid([dataclasses.replace(s,theta=fit['best_theta']) for s in specs[1:]],cache,3)
    held_obs=[o for o in obs if o['task_id']!=specs[0].task_id]
    spatial_score=score(predicted,held_obs);assert spatial_score<.1 and spatial_score<baseline_score*.02
    # Unseen prior year: no 1999 observations participate in fitting.
    options=copy.deepcopy(specs[0].options)
    options['overrides']=[{'target':{'node':'Simulations/Simulation/Clock','property':'Start'},'value':'1999-01-01T00:00:00'},
                          {'target':{'node':'Simulations/Simulation/Clock','property':'End'},'value':'1999-12-31T00:00:00'}]
    options['output_checks'][0].update(start='1999-01-01',end='1999-12-31',rows=365)
    year=dataclasses.replace(specs[0],task_id='r0c0-year1999',options=options)
    year_truth=run(dataclasses.replace(year,theta={'rue':truth}),cache)
    year_fit=run(dataclasses.replace(year,theta=fit['best_theta']),cache)
    assert year_truth.status in ('success','cached') and year_fit.status in ('success','cached')
    temporal_score=score([year_fit],observations(year_truth));assert temporal_score<.1
    # LHS and the public LOEO function exercise disjoint site folds, also without truth as start.
    fold_obs=[o for o in obs if o['task_id'] in {s.task_id for s in specs[:2]}]
    folds=leave_one_site_out(specs[:2],fold_obs,params,cache,method='lhs',n=8,seed=23)
    assert len(folds)==2 and all(math.isfinite(f['validation_score']) and f['validation_score']<baseline_score for f in folds)
    # Observations are not cached into model executions: changing observations changes scores.
    altered=copy.deepcopy(held_obs);altered[0]['value']+=altered[0]['sigma']*5
    assert score(predicted,altered)!=spatial_score
    report={'purpose':'Synthetic integration recovery and held-out prediction; not field validation',
       'truth_rue':truth,'start_rue':start,'estimated_rue':fitted,'diffevo_evaluations':n_eval, 'truth_supplied_as_start':False,
       'baseline_score':baseline_score,'training_score':fit['training_score'],
       'held_out_spatial_score':spatial_score,'held_out_year1999_score':temporal_score,
       'lhs_leave_one_site_out':folds,'changed_observations_change_score':True}
    (out/'calibration-validation.json').write_text(json.dumps(report,indent=2,allow_nan=False))
    (out/'observations.json').write_text(json.dumps(obs,indent=2))
    (out/'predictions.json').write_text(json.dumps([dataclasses.asdict(r) for r in known],indent=2))
    print(json.dumps(report,indent=2),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('grid_config');p.add_argument('output');a=p.parse_args();validate(a.grid_config,a.output)
