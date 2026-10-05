"""Run the complete operational APSIM integration suite.

Use --live-weather to refresh NASA POWER; otherwise replay committed responses.
Field-data validation is outside this suite; record the actual operating system.
"""
import argparse,json,platform,shutil,subprocess,sys,time
from pathlib import Path


def validate(engine,output,live=False,rscript='Rscript'):
    root=Path(__file__).resolve().parents[1];scripts=root/'scripts';out=Path(output).resolve()
    out.mkdir(parents=True,exist_ok=True)
    r=shutil.which(rscript)
    if not r:raise RuntimeError('Rscript is required for complete validation; supply --rscript with its path')
    def py(name,*args):return [sys.executable,str(scripts/name),*map(str,args)]
    jobs=[('baseline',py('validate_apsim.py',engine,out/'baseline')),
          ('native-adapters',py('validate_native_apsim_adapters.py',engine,out/'baseline',out/'native-adapters')+['--rscript',r]),
          ('grid',py('validate_apsim_grid.py',engine,out/'grid')+(['--live-weather'] if live else [])),
          ('edges',py('validate_apsim_edges.py',out/'grid/grid.json',out/'edges')),
          ('crash',py('validate_apsim_crash.py',out/'grid/grid.json',out/'crash')),
          ('continuous',py('validate_continuous.py',engine,out/'continuous')),
          ('calibration',py('validate_apsim_calibration.py',out/'grid/grid.json',out/'calibration')),
          ('phenology',py('validate_apsim_phenology.py',out/'grid/grid.json',out/'phenology')),
          ('r-prepare',py('prepare_r_grid_validation.py',out/'grid/grid.json',out/'r-grid')),
          ('r-baseline',[r,'--vanilla',str(scripts/'validate_r_bridge.R'),str(root.parent),str(out/'baseline')]),
          ('r-grid',[r,'--vanilla',str(scripts/'validate_r_grid.R'),str(root.parent),str(out/'r-grid/r-grid-input.json')])]
    provenance = Path(engine) / 'provenance.json'
    report={'scope':f'APSIM NG operational integration on {platform.system()}; synthetic calibration observations',
            'platform':platform.platform(), 'architecture':platform.machine(),
            'python':sys.version, 'rscript':r,
            'engine_provenance':json.loads(provenance.read_text()) if provenance.exists() else None,
            'checks':[]}
    for name,command in jobs:
        print('Validating '+name,flush=True);start=time.monotonic()
        with (out/(name+'.log')).open('w') as log:status=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT).returncode
        report['checks'].append({'name':name,'passed':status==0,'seconds':time.monotonic()-start})
        (out/'suite.json').write_text(json.dumps(report,indent=2))
        if status:raise RuntimeError(f'{name} failed; see {out/(name+".log")}')
    report['passed']=True;(out/'suite.json').write_text(json.dumps(report,indent=2));print('All operational integration checks passed',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('engine');p.add_argument('output');p.add_argument('--live-weather',action='store_true');p.add_argument('--rscript',default='Rscript');a=p.parse_args()
    validate(a.engine,a.output,a.live_weather,a.rscript)
