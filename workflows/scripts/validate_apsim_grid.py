"""Real 2x2 APSIM grid, independent SQLite oracle, cache/failure/restart checks.

Weather: live NASA POWER or saved responses. Soil: explicitly labelled scenarios
based on the supplied APSIM profile, not measured soils for these coordinates.
"""
import argparse
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import dataclasses
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import numpy as np
import pandas as pd
from cropmodel_runtime import RunSpec, run, run_grid
from cropmodel_runtime.adapters import _node
from cropmodel_runtime.core import digest, tree_digest
from cropmodel_data import nasa_power, read_soil_csv, stage_apsim_inputs

ROOT=Path(__file__).resolve().parents[1]
EXAMPLE=ROOT/'examples/apsim_wheat'
CELLS=[('r0c0',-27.18,151.26),('r0c1',-27.18,151.76),('r1c0',-27.68,151.26),('r1c1',-27.68,151.76)]


def prepare(engine,out,live=False):
    out=Path(out).resolve();out.mkdir(parents=True,exist_ok=True)
    fixtures=ROOT/'examples/apsim_grid/providers'
    captured=out/'provider_responses';captured.mkdir(parents=True,exist_ok=True)
    soils=out/'soil_scenarios';soils.mkdir(parents=True,exist_ok=True)
    tree=json.loads((EXAMPLE/'Wheat.apsimx').read_text());soilpath='Simulations/Simulation/Field/Soil'
    physical=_node(tree,soilpath+'/Physical');crop=_node(tree,soilpath+'/Physical/WheatSoil');organic=_node(tree,soilpath+'/Organic')
    def cell(item):
        i,(name,lat,lon)=item;response=fixtures/(name+'-power.json')
        if live:
            weather=nasa_power(lat,lon,'1998-12-31','2001-01-01',out/'provider_cache')
            key=hashlib.sha256(weather.attrs['provenance']['url'].encode()).hexdigest()
            shutil.copy2(out/'provider_cache'/(key+'.json'),captured/(name+'-power.json'))
        else:
            weather=nasa_power(lat,lon,'1998-12-31','2001-01-01',out/'provider_cache',response=json.loads(response.read_text()))
        thickness=np.array(physical['Thickness']);bottom=np.cumsum(thickness)
        soil=pd.DataFrame(dict(top_mm=bottom-thickness,bottom_mm=bottom,
            bulk_density_g_cm3=physical['BD'],ll15=physical['LL15'],
            dul=np.array(physical['DUL'])+i*.004,sat=physical['SAT'],
            soc_percent=np.array(organic['Carbon'])*(1+i*.05),air_dry=physical['AirDry'],
            crop_ll=crop['LL'],crop_kl=crop['KL'],crop_xf=crop['XF'],
            initial_water=np.array(physical['DUL'])+i*.004))
        soilfile=soils/(name+'-soil.csv');soil.to_csv(soilfile,index=False)
        soil=read_soil_csv(soilfile);soil.attrs['provenance']['interpretation']='Template-derived test scenario; not a measured grid-cell soil'
        folder=out/'inputs'/name
        if folder.exists():shutil.rmtree(folder)
        stage_apsim_inputs(EXAMPLE,'Wheat.apsimx',weather,soil,folder,latitude=lat,longitude=lon,
            soil_path=soilpath,weather_path='Simulations/Simulation/Weather',tav=19.09,amp=14.63)
        staged=json.loads((folder/'Wheat.apsimx').read_text())
        manager=_node(staged,'Simulations/Simulation/Field/Sow using a variable rule')
        values={'StartDate':'1-jun','EndDate':'1-jun','MinESW':'0','MinRain':'0'}
        for parameter in manager['Parameters']:
            if parameter['Key'] in values:parameter['Value']=values[parameter['Key']]
        (folder/'Wheat.apsimx').write_text(json.dumps(staged,indent=2))
        cfg=json.loads((EXAMPLE/'task.json').read_text());cfg['task_id']=name;cfg['template_dir']=str(folder)
        cfg['command']=json.loads((Path(engine)/'command.json').read_text())
        # Only the Linux engine bundle ships .NET separately.
        cfg['runtime_files']=[str((Path(engine)/part).resolve()) for part in ('opt/apsim','usr/share/dotnet')
                              if part=='opt/apsim' or (Path(engine)/part).is_dir()]
        cfg['metadata']={'site_id':name,'scenario_id':'wheat-2000','latitude':lat,'longitude':lon}
        cfg['options']={'output_checks':[
            {'table':'Daily','simulations':[1],'date_column':'Date','start':'2000-01-01','end':'2000-12-31','rows':366,'finite_columns':['LAI','Biomass','Zadok']},
            {'table':'Seasonal','simulations':[1],'rows':1,'finite_columns':['Yield','Biomass','Zadok','HarvestDOY']}]}
        return RunSpec(**cfg)
    return list(ThreadPoolExecutor(2).map(cell,enumerate(CELLS)))


def oracle(spec,result):
    with tempfile.TemporaryDirectory() as tmp:
        native=Path(tmp)/'native';shutil.copytree(spec.template_dir,native)
        proc=subprocess.run(spec.command+['Wheat.apsimx','--cpu-count=1'],cwd=native,capture_output=True,text=True,timeout=60)
        assert proc.returncode==0,proc.stdout+proc.stderr
        with closing(sqlite3.connect(native/'Wheat.db')) as con:   # Windows cannot delete an open file
            # Independent direct SQL oracle: does not use the adapter normalization code.
            expected={}
            for table,kind,columns in [('Daily','daily',{'LAI':'lai','Biomass':'biomass','Zadok':'zadok'}),
                                       ('Seasonal','seasonal',{'Yield':'yield','Biomass':'biomass','Zadok':'zadok','HarvestDOY':'harvest_doy'})]:
                con.row_factory=sqlite3.Row
                for row in con.execute('SELECT * FROM '+table):
                    for col,var in columns.items():
                        expected[(str(row['SimulationID']),kind,str(row['Date'])[:10] if kind=='daily' else None,var)]=row[col]
            actual={(r['simulation'],r['kind'],r['date'],r['variable']):r['value'] for r in result.records}
            assert expected.keys()==actual.keys()
            assert all(abs(expected[k]-actual[k])<1e-9 for k in expected)
    return len(expected)


def validate(engine,out,live=False):
    out=Path(out).resolve();specs=prepare(engine,out,live);cache=out/'parallel'
    before=[tree_digest(s.template_dir) for s in specs]
    parallel=run_grid(specs,cache,workers=4)
    assert all(r.status in ('success','cached') for r in parallel),[(r.task_id,r.message) for r in parallel]
    serial=run_grid(specs,out/'serial',workers=1)
    assert all(a.records==b.records for a,b in zip(parallel,serial))
    assert all(r.status=='cached' for r in run_grid(specs,cache,4))
    sizes=list(ThreadPoolExecutor(2).map(lambda pair:oracle(*pair),zip(specs,parallel)))
    assert before==[tree_digest(s.template_dir) for s in specs]
    # Missing weather, a real engine error after outputs have begun, and an actual timeout.
    base=specs[0]
    error=dataclasses.replace(base,task_id='invalid-report',options={'overrides':[{'target':{'node':'Simulations/Simulation/Field/Daily','property':'VariableNames'},'value':['[Clock].Today as Date','[Wheat].NoSuchProperty as LAI']}]})
    timeout=dataclasses.replace(base,task_id='timeout',timeout=.001)
    missing=dataclasses.replace(base,task_id='missing',options={'overrides':[{'target':{'node':'Simulations/Simulation/Weather','property':'FileName'},'value':'missing.met'}]})
    failures=run_grid([error,timeout,missing,base],out/'failures',workers=4)
    assert all(r.status=='error' for r in failures[:3]) and failures[3].status in ('success','cached'),[(r.status,r.message) for r in failures]
    assert all(not (Path(r.run_dir).parent/'result.json').exists() for r in failures[:3])
    assert run(error,out/'failures').status=='error'
    repaired=run(dataclasses.replace(error,options=base.options),out/'failures');assert repaired.status in ('success','cached')
    # Corruption must force recomputation, while unaffected grid cells remain cached.
    (Path(parallel[0].run_dir).parent/'result.json').write_text('{}')
    restarted=run_grid(specs,cache,4)
    assert [r.status for r in restarted]==['success','cached','cached','cached']
    assert restarted[0].records==parallel[0].records
    # A changed weather file is a new cache identity even under the same task ID.
    change=out/'changed';shutil.copytree(base.template_dir,change,dirs_exist_ok=True)
    met=change/'cell.met';lines=met.read_text().splitlines()
    fields=lines[-1].split();fields[-1]=str(float(fields[-1])+1);lines[-1]=' '.join(fields);met.write_text('\n'.join(lines)+'\n')
    changed=run(dataclasses.replace(base,template_dir=str(change)),cache)
    assert changed.status in ('success','cached') and changed.fingerprint!=parallel[0].fingerprint
    assert run(base,cache).status=='cached'
    # Fresh Python process restart, rather than merely replaying within a thread.
    config=out/'grid.json';config.write_text(json.dumps({'tasks':[dataclasses.asdict(s) for s in specs],'cache_dir':str(cache),'workers':4},indent=2))
    import sys
    proc=subprocess.run([sys.executable,'-m','cropmodel_runtime.cli',str(config),'--output',str(out/'fresh-process.json')],capture_output=True,text=True)
    assert proc.returncode==0,proc.stderr
    assert all(r['status']=='cached' for r in json.loads((out/'fresh-process.json').read_text()))
    report={'engine':subprocess.check_output(specs[0].command+['--version'],text=True).strip(),'grid':'2x2, 0.5 degree spacing near Dalby','cells':len(specs),
       'weather':'NASA POWER live retrieval' if live else 'Recorded NASA POWER response replay',
       'soil':'Explicit supplied template-derived scenarios, not measured cell soils',
       'independent_sql_oracle_records':sum(sizes),'serial_parallel_equal':True,'restart':'fresh Python process passed',
       'failure_isolation_timeout_repair_corruption_weather_invalidation':'passed',
       'cells_summary':[{'cell':r.task_id,'peak_lai':max(x['value'] for x in r.records if x['variable']=='lai'),
          'yield_kg_ha':next(x['value'] for x in r.records if x['variable']=='yield')} for r in parallel]}
    (out/'grid-validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2),flush=True)
    return specs,parallel

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('engine');p.add_argument('output');p.add_argument('--live-weather',action='store_true');a=p.parse_args()
    validate(a.engine,a.output,a.live_weather)
