"""Synthetic DSSAT parameter recovery with held-out management treatments.

Consumes r-task-config.json produced by validate_dssat.py. Not field validation.
"""
import argparse,dataclasses,json
from pathlib import Path
from cropmodel_runtime import RunSpec,run
from cropmodel_calibration import calibrate_specs,score

def validate(baseline_config, output):
    out=Path(output).resolve();out.mkdir(parents=True,exist_ok=True);cfg=json.loads(Path(baseline_config).read_text());base=RunSpec(**cfg['tasks'][0]);p=dict(name='p1',lower=200.,upper=300.,start=200.,target=dict(kind='cultivar',file='MZCER048.CUL',id='IB0035',field='P1'))
    train=dataclasses.replace(base,task_id='train',parameters=[p],options={'treatments':[1]});held=dataclasses.replace(base,task_id='held',parameters=[p],options={'treatments':[2,3,4,5,6]});cache=out/'calibration-cache'
    def obs(s):
     result=run(dataclasses.replace(s,theta={'p1':250.}),cache);assert result.status in ('success','cached'),result.message
     return [dict(r,sigma=100. if r['variable']=='yield' else 1.) for r in result.records if r['variable'] in ('yield','maturity_days')]
    train_obs=obs(train);held_obs=obs(held)
    fit=calibrate_specs([train],train_obs,[p],cache,method='grid',n=5,seed=42)
    held_result=run(dataclasses.replace(held,theta=fit['best_theta']),cache);held_score=score([held_result],held_obs)
    assert fit['best_theta']['p1']==250.,fit
    assert held_score==0.,held_score
    report={'purpose':'Synthetic DSSAT parameter recovery and held-out treatments; not field validation or LOEO','truth':250.,'start':200.,'estimated':fit['best_theta']['p1'],'training_score':fit['training_score'],'held_out_treatment_score':held_score,'passed':True}
    (out/'calibration-validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))

if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline_config");parser.add_argument("output")
    args=parser.parse_args();validate(args.baseline_config,args.output)
