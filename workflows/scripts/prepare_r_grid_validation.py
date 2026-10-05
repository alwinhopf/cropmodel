import argparse,dataclasses,json
from pathlib import Path
from cropmodel_runtime import RunSpec,run_grid
from cropmodel_runtime.rpc import clean
from cropmodel_calibration import calibrate,score

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('grid_config');p.add_argument('output');a=p.parse_args()
    out=Path(a.output).resolve();out.mkdir(parents=True,exist_ok=True)
    cfg=json.loads(Path(a.grid_config).read_text());specs=[RunSpec(**s) for s in cfg['tasks']]
    results=run_grid(specs,cfg['cache_dir'],4)
    obs=[dict(r,sigma=.1 if r['variable']=='lai' else 150) for r in results[0].records if r['variable'] in ('lai','biomass','yield') and (r['kind']=='seasonal' or r['date'][5:] in ('07-15','08-15','09-15'))]
    params=[dict(name='rue',lower=1.2,upper=1.8,start=1.3)]
    fit=calibrate(specs[:1],obs,params,cfg['cache_dir'],method='lhs',n=4,seed=11)
    payload={'config':cfg,'results':[dataclasses.asdict(r) for r in results],'observations':obs,'parameters':params,'score':score(results,obs),'fit':fit}
    (out/'r-grid-input.json').write_text(json.dumps(clean(payload),indent=2))
