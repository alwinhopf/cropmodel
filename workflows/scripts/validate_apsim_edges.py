"""Real engine checks for no sowing, multiple simulations, and nested input paths."""
import argparse,copy,dataclasses,json,shutil
from pathlib import Path
from cropmodel_runtime import RunSpec,run


def validate(config,output):
    out=Path(output).resolve();out.mkdir(parents=True,exist_ok=True)
    base=RunSpec(**json.loads(Path(config).read_text())['tasks'][0])
    fallow_options=copy.deepcopy(base.options)
    fallow_options['overrides']=[{'target':{'node':'Simulations/Simulation/Field/Sow using a variable rule','manager_key':'MinRain'},'value':1000000}]
    expected_yield=run(dataclasses.replace(base,task_id='no-sow-yield-required',options=fallow_options),out/'cache')
    assert expected_yield.status=='error' and 'Seasonal' in expected_yield.message
    fallow_options['output_checks']=fallow_options['output_checks'][:1]
    fallow=run(dataclasses.replace(base,task_id='fallow-daily',options=fallow_options,mappings=[m for m in base.mappings if m['kind']=='daily']),out/'cache')
    assert fallow.status in ('success','cached') and len(fallow.records)==1098 and all(r['value']==0 for r in fallow.records)
    nested=out/'nested';shutil.copytree(base.template_dir,nested,dirs_exist_ok=True)
    (nested/'scenario').mkdir(exist_ok=True)
    tree=json.loads((nested/'Wheat.apsimx').read_text())
    simulation=next(n for n in tree['Children'] if n['Name']=='Simulation')
    next(n for n in simulation['Children'] if n['Name']=='Weather')['FileName']='../cell.met'
    (nested/'scenario/Wheat.apsimx').write_text(json.dumps(tree,indent=2))
    nested_run=run(dataclasses.replace(base,task_id='nested',template_dir=str(nested),entrypoint='scenario/Wheat.apsimx'),out/'cache')
    assert nested_run.status in ('success','cached'),nested_run.message
    multiple=out/'multiple';shutil.copytree(base.template_dir,multiple,dirs_exist_ok=True)
    tree=json.loads((multiple/'Wheat.apsimx').read_text())
    duplicate=copy.deepcopy(next(n for n in tree['Children'] if n['Name']=='Simulation'));duplicate['Name']='Second'
    tree['Children'].append(duplicate);(multiple/'Wheat.apsimx').write_text(json.dumps(tree,indent=2))
    opts=copy.deepcopy(base.options)
    for check in opts['output_checks']:check['simulations']=[1,2]
    multi=run(dataclasses.replace(base,task_id='two-simulations',template_dir=str(multiple),options=opts),out/'cache')
    assert multi.status in ('success','cached'),multi.message
    assert len(multi.records)==2204 and {r['simulation'] for r in multi.records}=={'1','2'}
    report={'fallow_daily_only':'passed','required_harvest_missing_fails':'passed','nested_relative_weather':'passed','two_internal_simulations_records':2204}
    (out/'edges-validation.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('grid_config');p.add_argument('output');a=p.parse_args();validate(a.grid_config,a.output)
