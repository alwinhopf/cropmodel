"""Real APSIM integration validation; observations below are synthetic smoke data."""
import argparse
from contextlib import closing
import dataclasses
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import pandas as pd
from cropmodel_runtime import RunSpec, run, run_grid
from cropmodel_runtime.adapters import _records
from cropmodel_runtime.rpc import clean
from cropmodel_calibration import calibrate, score


def validate(engine, output, calibrate_n=4):
    root=Path(__file__).resolve().parents[1]
    example=root/'examples/apsim_wheat'
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    config=json.loads((example/'task.json').read_text())
    config['template_dir']=str(example)
    config['command']=json.loads((Path(engine)/'command.json').read_text())
    config['runtime_files']=[str((Path(engine)/'opt/apsim').resolve())]
    spec=RunSpec(**config)
    # An independent direct invocation is the oracle for parsing/adapter equivalence.
    with tempfile.TemporaryDirectory() as temp:
        work=Path(temp)/'native';shutil.copytree(example,work)
        native=subprocess.run(spec.command+['Wheat.apsimx','--cpu-count=1'],cwd=work,capture_output=True,text=True,timeout=60)
        (output/'native-execution.log').write_text(native.stdout+native.stderr)
        assert native.returncode==0,native.stdout+native.stderr
        with closing(sqlite3.connect(work/'Wheat.db')) as con:   # Windows cannot delete an open file
            tables={name:pd.read_sql_query('SELECT * FROM "'+name+'"',con) for name in ('Daily','Seasonal')}
        expected=_records(spec,tables)
    result=run(spec,output/'cache');assert result.status in ('success','cached'),result.message
    assert result.records==expected,'Adapter differs from native simulation'
    repeated=run(spec,output/'cache');assert repeated.status=='cached' and repeated.records==expected
    daily=tables['Daily'];season=tables['Seasonal']
    assert len(daily)==366 and len(season)==1
    assert daily['LAI'].max()>0 and season['Yield'].iloc[0]>0
    assert daily['Zadok'].max()>=90
    # Select sparse active-growth observations; distinct weights express different units.
    obs=[dict(r,sigma=0.2 if r['variable']=='lai' else 200 if r['variable'] in ('biomass','yield') else 5)
         for r in expected if r['kind']=='seasonal' or (r['date'] in ('2000-07-15','2000-08-15','2000-09-15') and r['variable']!='zadok')]
    assert score([result],obs)==0
    params=[dict(name='rue',lower=1.2,upper=1.8,start=1.5),dict(name='grain_fill_tt',lower=450,upper=650,start=545.)]
    fit=calibrate([spec],obs,params,output/'cache',n=calibrate_n,seed=17)
    assert fit['training_score']==0
    assert any(h['score']>0 for h in fit['history']),'Parameters have no output effect'
    fit['purpose']='Synthetic software recovery test with truth included in initial design; not field validation or proof of identifiability.'
    bad=dataclasses.replace(spec,task_id='bad-weather',options={'overrides':[{'target':{'node':'Simulations/Simulation/Weather','property':'FileName'},'value':'missing.met'}]})
    grid=run_grid([spec,bad],output/'cache',2)
    assert [x.status for x in grid]==['cached','error'], [(x.status,x.message,x.fingerprint) for x in grid]
    retry=run(bad,output/'cache');assert retry.status=='error'
    recovered=run(dataclasses.replace(bad,options={}),output/'cache');assert recovered.status in ('success','cached')
    report={'engine_version':subprocess.check_output(spec.command+['--version'],text=True).strip(),
      'native_adapter_exact_equality':True,'normalized_records':len(expected),'daily_rows':len(daily),
      'peak_lai':float(daily.LAI.max()),'harvest_date':season.Date.iloc[0],
      'yield_kg_ha':float(season.Yield.iloc[0]),'biomass_kg_ha':float(season.Biomass.iloc[0]),
      'cache_restart_and_failed_task_checks':'passed','calibration':fit}
    (output/'apsim-validation.json').write_text(json.dumps(clean(report),indent=2,allow_nan=False))
    (output/'apsim-baseline.json').write_text(json.dumps(expected,indent=2))
    (output/'synthetic-observations.json').write_text(json.dumps(obs,indent=2))
    (output/'r-task-config.json').write_text(json.dumps({'tasks':[dataclasses.asdict(spec)],'cache_dir':str(output/'cache')},indent=2))
    print(json.dumps(clean(report),indent=2))
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('engine');parser.add_argument('output');args=parser.parse_args()
    validate(args.engine,args.output)
